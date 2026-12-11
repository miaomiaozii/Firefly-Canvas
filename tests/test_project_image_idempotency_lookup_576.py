import base64
import copy
import io
import json
import time
import uuid
from contextlib import closing
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from PIL import Image

import main
from app.routers import api_project_library as router
from firefly_projects import ProjectStore


ORIGIN = "http://127.0.0.1"
KEY = "browser:issue-576:lost-response"
NODE = "image-result"
PROVIDER = "fake-576"


def request_payload(key=KEY, node=NODE, revision=1):
    return main.ProjectImageGenerationRequest(
        prompt="ASGI regression, no real provider",
        provider_id=PROVIDER,
        result_node_id=node,
        idempotency_key=key,
        base_revision=revision,
    ).model_dump()


def pending_record(key=KEY, node=NODE, **fields):
    return {
        "taskId": f"project_img_{uuid.uuid4().hex}",
        "kind": "image",
        "count": 1,
        "idempotencyKey": key,
        "requestPayload": request_payload(key, node),
        **fields,
    }


@pytest.fixture
def harness(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path / "projects", snapshot_delay=0)
    monkeypatch.setattr(main, "FIREFLY_PROJECT_STORE", store)
    tasks = {}
    monkeypatch.setattr(main, "CANVAS_TASKS", tasks)
    monkeypatch.setattr(router, "CANVAS_TASKS", tasks)
    monkeypatch.setattr(router, "PROJECT_IMAGE_GENERATION_FUTURES", {})
    monkeypatch.setattr(router, "PROJECT_IMAGE_GENERATION_ORPHANS", {})
    image = io.BytesIO()
    Image.new("RGB", (3, 2), "green").save(image, format="PNG")
    b64 = base64.b64encode(image.getvalue()).decode("ascii")
    providers = [{
        "id": PROVIDER, "name": "ASGI fake", "enabled": True, "protocol": "openai",
        "base_url": "https://provider.invalid/v1", "image_models": ["fake-square"],
        "image_model_capabilities": {"fake-square": {
            "sizes": ["1024x1024"], "media_types": ["image"],
            "aspect_ratios": ["1:1"], "resolutions": ["1k"], "max_reference_images": 0,
        }},
    }]
    # Closing the client directly avoids running app startup against the fixture.
    try:
        with (
            closing(TestClient(main.app, base_url=ORIGIN, headers={"referer": f"{ORIGIN}/smart-canvas"},
                               raise_server_exceptions=False)) as client,
            patch.object(main, "load_api_providers", return_value=providers) as resolve,
            patch.object(main, "generate_ai_image", return_value=(
                {"type": "b64", "value": b64, "mime_type": "image/png"}, {"data": [{"b64_json": b64}]},
            )) as generate,
        ):
            yield store, client, resolve, generate
    finally:
        store.close()


def make_project(store, *, journal=False):
    project_id = store.create_project("Issue 576 isolated project")["id"]
    node = {"id": NODE, "type": "smart-image", "images": []}
    if journal:
        node["generationSubmissions"] = [{
            "idempotencyKey": KEY, "requestPayload": request_payload(), "outcome": "unknown",
            "pendingHistoryId": "generation-browser-576", "count": 1,
        }]
    store.apply_mutations(project_id, [{"op": "upsert_node", "node": node}], base_revision=0)
    store.flush(project_id)
    return project_id


def add_pending(store, project_id, pending):
    revision = store.open_project(project_id)["canvas"]["revision"]
    store.begin_image_generation(project_id, NODE, pending, base_revision=revision)
    store.flush(project_id)


def lookup_project_file_snapshot(store):
    return {p.relative_to(store.root): p.read_bytes() for p in store.root.rglob("*") if p.is_file()}


def lookup(harness, project_id, *, key=KEY, node=NODE, headers=None):
    store, client, resolve, generate = harness
    with main.CANVAS_TASK_LOCK:
        registry_before = copy.deepcopy(main.CANVAS_TASKS)
        futures_before = dict(router.PROJECT_IMAGE_GENERATION_FUTURES)
    project_before = lookup_project_file_snapshot(store)
    calls_before = (resolve.call_count, generate.call_count)
    with (
        patch.object(router, "run_routed_image_candidate", side_effect=AssertionError("unexpected provider execution")) as routed,
        patch.object(router, "ensure_project_image_generation_executor", side_effect=AssertionError("unexpected scheduling")) as executor,
        patch.object(router, "create_project_image_task_core", side_effect=AssertionError("unexpected admission")) as admission,
        patch.object(router, "reap_orphan_project_image_pending", side_effect=AssertionError("unexpected reaping")) as reap,
    ):
        response = client.get(
            f"/api/project-library/{project_id}/image-generation-tasks/by-idempotency",
            params={"idempotency_key": key, "result_node_id": node}, headers=headers,
        )
    calls = (resolve.call_count, generate.call_count)
    print(f"lookup {response.status_code}: provider resolution/execution {calls_before} -> {calls}")
    assert calls == calls_before, "lookup touched provider seam"
    assert (routed.call_count, executor.call_count, admission.call_count, reap.call_count) == (0, 0, 0, 0)
    assert lookup_project_file_snapshot(store) == project_before
    with main.CANVAS_TASK_LOCK:
        assert main.CANVAS_TASKS == registry_before
        assert router.PROJECT_IMAGE_GENERATION_FUTURES == futures_before
    return response


def assert_match(response, task_id, key=KEY):
    assert response.status_code == 200, response.text
    assert response.json() == {"task_id": task_id, "idempotency_key": key}


def test_registered_pending_survives_a_cold_store_without_provider_calls(harness, monkeypatch):
    store, client, resolve, generate = harness
    project_id = make_project(store, journal=True)
    pending = pending_record()
    add_pending(store, project_id, pending)
    cold = ProjectStore(store.root, snapshot_delay=0)
    try:
        monkeypatch.setattr(main, "FIREFLY_PROJECT_STORE", cold)
        assert_match(lookup((cold, client, resolve, generate), project_id), pending["taskId"])
        assert cold._canvases == cold._histories == {}
    finally:
        cold.close()
    assert (resolve.call_count, generate.call_count) == (0, 0)


def test_real_asgi_admission_then_live_and_history_lookup_do_not_reenter_provider(harness, monkeypatch):
    store, client, resolve, generate = harness
    project_id = make_project(store)
    submitted = client.post(f"/api/project-library/{project_id}/image-generation-tasks", json=request_payload())
    assert submitted.status_code == 202, submitted.text
    task_id = submitted.json()["task_id"]
    with main.CANVAS_TASK_LOCK:
        future = router.PROJECT_IMAGE_GENERATION_FUTURES.get(task_id)
    if future:
        future.result(timeout=5)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        with main.CANVAS_TASK_LOCK:
            task = dict(main.CANVAS_TASKS[task_id])
            if task["status"] not in {"queued", "running"} and task_id not in router.PROJECT_IMAGE_GENERATION_FUTURES:
                break
        time.sleep(0.01)
    assert task["status"] == "succeeded", task
    assert (resolve.call_count, generate.call_count) == (2, 1)
    history_path = store.root / project_id / "history.json"
    assert any(row["task_id"] == task_id for row in json.loads(history_path.read_text(encoding="utf-8"))["records"])
    # Hide durable history briefly to exercise the registry path independently.
    original_history = history_path.read_bytes()
    history_path.write_text('{"records":[]}', encoding="utf-8")
    assert_match(lookup(harness, project_id), task_id)
    history_path.write_bytes(original_history)
    with main.CANVAS_TASK_LOCK:
        del main.CANVAS_TASKS[task_id]
    cold = ProjectStore(store.root, snapshot_delay=0)
    try:
        monkeypatch.setattr(main, "FIREFLY_PROJECT_STORE", cold)
        assert_match(lookup((cold, client, resolve, generate), project_id), task_id)
        assert cold._canvases == cold._histories == {}
    finally:
        cold.close()
    assert (resolve.call_count, generate.call_count) == (2, 1)


def test_browser_marks_registering_reservations_and_other_projects_are_not_admissions(harness):
    store, _, resolve, generate = harness
    project_id = make_project(store, journal=True)
    other = make_project(store)
    task = pending_record()
    add_pending(store, other, task)
    task_id = task["taskId"]
    reservation = pending_record()
    staging_id = reservation["taskId"]
    # Registration has reached the in-memory canvas but not the durable snapshot.
    revision = store.open_project(project_id)["canvas"]["revision"]
    store.begin_image_generation(project_id, NODE, reservation, base_revision=revision)
    with main.CANVAS_TASK_LOCK:
        main.CANVAS_TASKS[staging_id] = {
            "id": staging_id, "type": "project-online-image", "project_id": project_id,
            "status": "registering", "progress": {"phase": "queued"}, "result_node_id": NODE,
            "idempotency_key": KEY, "request_payload": request_payload(),
        }
    assert lookup(harness, project_id).status_code == 404
    assert lookup(harness, "missing-project").status_code == 404
    for key, node in [(KEY + " ", NODE), (KEY, "other-node"), (KEY.upper(), NODE), (KEY, "")]:
        assert lookup(harness, other, key=key, node=node).status_code == 404
    assert_match(lookup(harness, other), task_id)
    assert (resolve.call_count, generate.call_count) == (0, 0)


@pytest.mark.parametrize("invalid", [
    "video", "agent", "agent-metadata", "local-edit", "payload-key", "payload-node", "missing-payload", "node-type",
])
def test_durable_pending_must_carry_exact_browser_image_identity(harness, invalid):
    store, _, _, _ = harness
    project_id = make_project(store)
    pending = pending_record()
    if invalid == "agent":
        pending["taskId"] = "agent_img_" + uuid.uuid4().hex
    elif invalid == "agent-metadata":
        pending.update(source_node_id="agent-source", op_id="agent-op")
    elif invalid == "payload-key":
        pending["requestPayload"]["idempotency_key"] = "other-key"
    elif invalid == "payload-node":
        pending["requestPayload"]["result_node_id"] = "other-node"
    elif invalid == "missing-payload":
        del pending["requestPayload"]
    add_pending(store, project_id, pending)
    if invalid in {"node-type", "video", "local-edit"}:
        path = store.root / project_id / "canvas.json"
        canvas = json.loads(path.read_text(encoding="utf-8"))
        if invalid == "node-type":
            canvas["nodes"][0]["type"] = "smart-prompt"
        else:
            # Admission stamps the real writer kind; this control needs a wrong kind on disk.
            node = next(node for node in canvas["nodes"] if node["id"] == NODE)
            task = next(task for task in node["pendingTasks"] if task["taskId"] == pending["taskId"])
            assert task["kind"] == "image"
            task["kind"] = invalid
        path.write_text(json.dumps(canvas), encoding="utf-8")
    assert lookup(harness, project_id).status_code == 404


def test_history_of_other_kind_and_wrong_payload_identity_do_not_match(harness):
    store, _, _, _ = harness
    project_id = make_project(store, journal=True)
    history = []
    for kind, task_id, payload in [
        ("online-video", pending_record()["taskId"], request_payload()),
        ("local-edit", pending_record()["taskId"], request_payload()),
        ("online-image", "agent_img_" + uuid.uuid4().hex, request_payload()),
        ("online-image", pending_record()["taskId"], request_payload(node="another-node")),
        ("online-image", pending_record()["taskId"], request_payload(key="another-key")),
        ("online-image", "", request_payload()),
    ]:
        history.append({
            "id": f"generation-{uuid.uuid4().hex}", "task_id": task_id, "type": kind,
            "status": "failed", "result_node_id": NODE, "idempotency_key": KEY, "request_payload": payload,
        })
    (store.root / project_id / "history.json").write_text(json.dumps({"records": history}), encoding="utf-8")
    assert lookup(harness, project_id).status_code == 404


def test_two_conflicting_durable_task_ids_do_not_pick_an_arbitrary_match(harness):
    store, _, _, _ = harness
    project_id = make_project(store)
    add_pending(store, project_id, pending_record())
    add_pending(store, project_id, pending_record())
    assert lookup(harness, project_id).status_code == 404


def test_lookup_does_not_repair_or_fall_back_to_backup_and_enforces_scope(harness):
    store, _, _, _ = harness
    project_id = make_project(store)
    add_pending(store, project_id, pending_record())
    assert lookup(harness, project_id, headers={"origin": "http://localhost"}).status_code == 403
    directory = store.root / project_id
    metadata_path = directory / "project.json"
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    metadata_path.write_text(json.dumps({**metadata, "id": "another-project"}), encoding="utf-8")
    assert lookup(harness, project_id).status_code == 404
    metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
    path = directory / "canvas.json"
    (directory / "canvas.json.bak").write_bytes(path.read_bytes())
    path.write_text("{broken", encoding="utf-8")
    assert lookup(harness, project_id).status_code == 404
    assert path.read_text(encoding="utf-8") == "{broken"
