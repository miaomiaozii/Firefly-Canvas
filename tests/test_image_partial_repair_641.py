"""Local startup repair fixtures for stale Browser image download IDs (#641)."""
from contextlib import closing
from copy import deepcopy
import hashlib
import io
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from app.services.result_downloads import ResultDownloads
from firefly_projects import ProjectStore


def _repair_png(color):
    buffer = io.BytesIO()
    Image.new("RGB", (7, 5), color).save(buffer, format="PNG")
    return buffer.getvalue()


def _repair_read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _repair_write(path, document):
    path.write_text(json.dumps(document), encoding="utf-8")


@pytest.fixture
def partial_repair_641(tmp_path):
    with closing(ProjectStore(tmp_path / "projects")) as store:
        project_id = store.create_project("Partial repair 641")["id"]
        project = store._project_directory(project_id)
        node_id = "partial-result-641"
        task_id = "project_img_" + "a" * 32
        canonical_id = "generation-" + "b" * 32
        stale_id = "generation-" + "c" * 32
        generation = "d" * 32
        folder = project / "private-result-downloads"
        folder.mkdir()
        sidecar = Path(store.image_result_download_queue_path(project_id, stale_id))
        record = store.import_media(project_id, _repair_png("green"), "result.png", "image/png")
        asset, size = record["asset_id"], record["size"]
        original = project / "media" / record["filename"]
        media_path = original.with_name("index.json")
        history_path, canvas_path = project / "history.json", project / "canvas.json"
        owner = {"id": stale_id, "task_id": task_id, "type": "online-image", "result_node_id": node_id,
                 "idempotency_key": "browser:641:repair", "created_at": 100,
                 "request_payload": {"n": 3, "result_node_id": node_id, "idempotency_key": "browser:641:repair"}}
        private, public, saved_outputs, slots = [], [], [], []
        # Equal bytes are not equal occurrences; each saved slot must prove its own output ID and order.
        for index, ident in enumerate(("e" * 32, "f" * 32)):
            slot = {"id": ident, "index": index, "output_id": "output-" + ident}
            output = {"asset_id": asset, "kind": "image", "output_id": slot["output_id"], "output_order": index}
            private.append({**slot, "candidate_index": index, "status": "succeeded", "output": deepcopy(output),
                            "actual_sha256": asset, "downloaded_bytes": size,
                            "upstream_task_id": "private-item-diagnostic", "url": "https://invalid.test/private.png"})
            public.append({**slot, "candidate_index": index, "status": "succeeded", "can_retrieve": False,
                           "downloaded_bytes": size, "total_bytes": size})
            slots.append(slot)
            saved_outputs.append(output)
        download = {"history_id": stale_id, "project_id": project_id, "task_id": task_id, "node_id": node_id,
                    "status": "generated_pending_download", "upstream_task_id": "public-diagnostic",
                    "node_exists": True, "total": 2, "downloaded": 2, "items": public}
        row = {**owner, "id": canonical_id, "status": "failed", "partial_generation": True, "completed_at": 200,
               "upstream_task_id": "row-diagnostic", "outputs": saved_outputs, "download_generation": generation,
               "download": download, "result_download_slots": slots, "failure": {"code": "KEEP_FAILURE"}}
        queue = {"history_id": stale_id, "project_id": project_id, "task_id": task_id, "node_id": node_id,
                 "generation": generation, "projects_identity": store.image_result_download_projects_identity(),
                 "history": owner, "status": "generated_pending_download", "upstream_task_id": "private-diagnostic",
                 "items": private}
        node = {"id": node_id, "type": "smart-image", "images": deepcopy(saved_outputs)}
        canvas = _repair_read(canvas_path)
        canvas["nodes"] = [node]
        history = {"records": [row], "metadata": {"keep": True}}

        def save():
            _repair_write(history_path, history)
            _repair_write(canvas_path, canvas)
            _repair_write(sidecar, queue)

        def run(receipts=()):
            from app.services import image_partial_repair

            return image_partial_repair.repair_browser_image_downloads(
                store, project_id, project, folder, store._result_download_history_by_id(project), receipts)

        save()
        yield SimpleNamespace(store=store, project=project, project_id=project_id, node_id=node_id, task_id=task_id,
                              canonical_id=canonical_id, stale_id=stale_id, folder=folder, sidecar=sidecar,
                              history_path=history_path, canvas_path=canvas_path, media_path=media_path, original=original,
                              row=row, history=history, queue=queue, node=node, canvas=canvas, save=save, run=run)


def _repair_supersede(sample):
    current = {**sample.row["outputs"][0], "output_id": "output-" + "1" * 32}
    sample.node["images"] = [current]
    sample.history["records"].append({
        "id": "generation-" + "1" * 32, "task_id": "project_img_" + "1" * 32,
        "result_node_id": sample.node_id, "type": "online-image", "status": "succeeded",
        "created_at": 250, "completed_at": 300, "outputs": [current],
    })


@pytest.mark.parametrize("superseded", [False, True])
def test_partial_repair_641_changes_only_download_before_unlink(partial_repair_641, superseded, monkeypatch):
    sample = partial_repair_641
    if superseded:
        _repair_supersede(sample)
    sample.save()
    expected = deepcopy(sample.history)
    download = expected["records"][0]["download"]
    download.update(history_id=sample.canonical_id, status="succeeded", error="", expires_at=None,
                    remaining_seconds=None, expiry_estimated=False)
    for item in download["items"]:
        item.update(error="", remaining_seconds=None, expiry_estimated=False)
    untouched = (sample.canvas_path, sample.media_path, sample.original)
    byte_snapshots = [path.read_bytes() for path in untouched]
    backup = sample.history_path.with_suffix(".json.bak")
    backup.write_bytes(b"preexisting backup")
    unlink = Path.unlink
    removed = []

    def assert_durable_before_unlink(path, *args, **kwargs):
        if path == sample.sidecar:
            assert _repair_read(sample.history_path) == expected
            removed.append(path)
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", assert_durable_before_unlink)
    assert sample.run() == {sample.stale_id}
    assert removed == [sample.sidecar]
    assert _repair_read(sample.history_path) == expected
    assert not sample.sidecar.exists()
    assert list(sample.folder.glob("generation-*.json")) == []
    assert [path.read_bytes() for path in untouched] == byte_snapshots
    assert backup.read_bytes() == b"preexisting backup"
    first = sample.history_path.read_bytes()
    assert sample.run() == set()
    assert sample.history_path.read_bytes() == first


@pytest.mark.parametrize("problem", [
    "wrong_library", "wrong_project", "wrong_node", "wrong_task", "wrong_owner", "wrong_generation",
    "wrong_request", "one_candidate", "pending", "tombstone", "detached", "restored", "undo_receipt", "retired",
    "missing_node", "missing_occurrence", "supersession_without_witness", "ambiguous_pointer", "ambiguous_task",
    "ambiguous_task_alias", "wrong_occurrence", "duplicate_item", "duplicate_occurrence", "download_available",
    "unsettled_private_item",
    "wrong_digest", "missing_digest", "wrong_size", "missing_original", "corrupt_bytes", "unsafe_path",
    "corrupt_history", "duplicate_history_key", "duplicate_canvas_key", "duplicate_media_key", "duplicate_queue_key",
])
def test_partial_repair_641_protects_unprovable_links(partial_repair_641, problem, monkeypatch):
    sample = partial_repair_641
    row, queue, node = sample.row, sample.queue, sample.node
    receipts = []
    if problem == "wrong_library":
        queue["projects_identity"] = "other-store"
    elif problem == "wrong_project":
        queue["project_id"] = "other-project"
    elif problem == "wrong_node":
        queue["node_id"] = queue["history"]["result_node_id"] = "other-node"
    elif problem == "wrong_task":
        queue["task_id"] = queue["history"]["task_id"] = "project_img_" + "2" * 32
        queue["upstream_task_id"] = row["upstream_task_id"]
    elif problem == "wrong_owner":
        queue["history"]["idempotency_key"] = "different-owner"
    elif problem == "wrong_generation":
        queue["generation"] = "2" * 32
    elif problem == "wrong_request":
        queue["history"]["request_payload"] = {**row["request_payload"], "n": 2}
    elif problem == "one_candidate":
        row["request_payload"]["n"] = 1
    elif problem == "pending":
        sample.canvas["nodes"].append({"id": "other-node", "pendingTasks": [{"taskId": sample.task_id}]})
    elif problem == "tombstone":
        _repair_supersede(sample)
        node["deletedOutputTombstones"] = [{"deleted_output_id": row["outputs"][0]["output_id"]}]
    elif problem == "detached":
        row["result_detached_reason"] = "restored_without_pending"
    elif problem == "restored":
        queue["restored"] = True
    elif problem == "undo_receipt":
        marker = sample.store.image_result_download_retirement_path(sample.project_id, sample.canonical_id)
        receipts = [(marker, sample.canonical_id, {"record": row}, 300, 300)]
    elif problem == "retired":
        sample.store._image_result_download_fence_path(sample.project_id, sample.stale_id).write_text("{}", encoding="utf-8")
    elif problem == "missing_node":
        sample.canvas["nodes"] = []
    elif problem == "missing_occurrence":
        node["images"] = node["images"][1:]
    elif problem == "supersession_without_witness":
        _repair_supersede(sample)
        sample.history["records"][-1]["result_node_id"] = "other-node"
    elif problem == "ambiguous_pointer":
        sample.history["records"].append({"id": "generation-" + "3" * 32, "download": row["download"]})
    elif problem == "ambiguous_task":
        sample.history["records"].append({"id": "generation-" + "3" * 32, "task_id": sample.task_id})
    elif problem == "ambiguous_task_alias":
        sample.history["records"].append({"id": "generation-" + "3" * 32,
                                          "task_id": "project_img_" + "3" * 32, "taskId": sample.task_id})
    elif problem == "wrong_occurrence":
        queue["items"][0]["output"]["output_id"] = "output-" + "3" * 32
    elif problem == "duplicate_item":
        queue["items"].append(queue["items"][0])
    elif problem == "duplicate_occurrence":
        sample.history["records"].append({"id": "generation-" + "3" * 32, "outputs": [row["outputs"][0]]})
    elif problem == "download_available":
        row["download"]["items"][0]["can_retrieve"] = True
    elif problem == "unsettled_private_item":
        queue["items"][0]["status"] = "pending"
    elif problem == "wrong_digest":
        queue["items"][0]["actual_sha256"] = "3" * 64
    elif problem == "missing_digest":
        del queue["items"][0]["actual_sha256"]
    elif problem == "wrong_size":
        queue["items"][0]["downloaded_bytes"] += 1
    elif problem == "missing_original":
        sample.original.unlink()
    elif problem == "corrupt_bytes":
        sample.original.write_bytes(b"x" * sample.original.stat().st_size)
    elif problem == "unsafe_path":
        index = _repair_read(sample.media_path)
        index["items"][row["outputs"][0]["asset_id"]]["filename"] = "../canvas.json"
        _repair_write(sample.media_path, index)
    sample.save()
    duplicates = {"duplicate_history_key": (sample.history_path, "records"),
                  "duplicate_canvas_key": (sample.canvas_path, "nodes"),
                  "duplicate_media_key": (sample.media_path, "items"),
                  "duplicate_queue_key": (sample.sidecar, "items")}
    if problem in duplicates:
        path, key = duplicates[problem]
        path.write_text('{"' + key + '":null,' + path.read_text(encoding="utf-8")[1:], encoding="utf-8")
    if problem == "corrupt_history":
        # The Store would skip the project if this were its initial read; simulate loss after that read.
        known = sample.store._result_download_history_by_id(sample.project)
        monkeypatch.setattr(sample.store, "_result_download_history_by_id", lambda _: known)
        sample.history_path.write_text("{", encoding="utf-8")
        _repair_write(sample.history_path.with_suffix(".json.bak"), sample.history)
    history_before, sidecar_before = sample.history_path.read_bytes(), sample.sidecar.read_bytes()
    assert sample.run(receipts) == {sample.stale_id}
    assert sample.history_path.read_bytes() == history_before
    assert sample.sidecar.read_bytes() == sidecar_before


def test_partial_repair_641_reopens_legacy_browser_partial_after_rerun(tmp_path):
    root = tmp_path / "legacy-projects"
    stale_id = "generation-" + "a" * 32
    canonical_id = "generation-" + "b" * 32
    generation, item_id = "c" * 32, "d" * 32
    rerun_id = "generation-" + "e" * 32
    task, rerun_task = "project_img_" + "a" * 32, "project_img_" + "b" * 32
    node_id, key = "legacy-browser-result-641", "legacy-browser-owner-641"
    body = _repair_png("green")
    with closing(ProjectStore(root)) as store:
        project_id = store.create_project("Legacy Browser #641")["id"]
        project_dir = store._project_directory(project_id)
        store.apply_mutations(project_id, [{"op": "upsert_node", "node": {
            "id": node_id, "type": "smart-image", "images": [],
        }}], base_revision=0)
        payload = {"n": 2, "result_node_id": node_id, "idempotency_key": key}
        store.begin_image_generation(project_id, node_id, {"taskId": task, "count": 2,
            "idempotencyKey": key, "requestPayload": payload}, base_revision=1)
        checkpoint = {"id": stale_id, "task_id": task, "idempotency_key": key,
            "result_node_id": node_id, "request_payload": payload, "created_at": 100,
            "type": "online-image", "outputs": []}
        slot = {"id": item_id, "index": 0, "output_id": "output-" + item_id, "candidate_index": 1}
        downloads = ResultDownloads(root, SimpleNamespace(FIREFLY_PROJECT_STORE=store))
        queue = {"history_id": stale_id, "project_id": project_id, "task_id": task,
            "node_id": node_id, "generation": generation, "projects_identity": store.image_result_download_projects_identity(),
            "status": "generated_pending_download", "upstream_task_id": "public-checkpoint-id", "history": checkpoint,
            "items": [{**slot, "status": "pending", "expires_at": 400, "expiry_estimated": True,
                       "expected_bytes": len(body), "upstream_task_id": "private-item-id",
                       "url": "https://invalid.test/private.png"}]}
        downloads.save(queue)
        pending_download = downloads.public(queue)
        assert pending_download["downloaded"] == 0 and pending_download["items"][0]["can_retrieve"] is True
        store.checkpoint_image_result_download(project_id, node_id, task, checkpoint, generation, pending_download)
        part = Path(store.image_result_download_path(project_id, node_id, task, stale_id, generation, item_id))
        part.write_bytes(body)
        digest = hashlib.sha256(body).hexdigest()
        original = store.import_image_result_download(project_id, node_id, task, stale_id, generation, item_id,
            "legacy.png", "image/png", digest)
        part.unlink()
        output = {"asset_id": original["asset_id"], "kind": "image", "output_id": slot["output_id"],
                  "output_order": 0, "name": original["name"]}
        sidecar_output = deepcopy(output)
        output["candidate_index"] = 1
        sidecar = Path(store.image_result_download_queue_path(project_id, stale_id))
        queue["upstream_task_id"] = "private-checkpoint-id"
        queue["items"][0].update(actual_sha256=digest, downloaded_bytes=len(body))
        downloads.save(queue)
        downloads.remember_saved(stale_id, sidecar_output, item_id, project_id=project_id, generation=generation)
        store.complete_image_generation(project_id, node_id, [sidecar_output], {**checkpoint, "status": "running",
            "completed_at": 150, "outputs": [output]}, task_id=task, require_pending=True, partial=True)
        failed = store.fail_image_generation(project_id, node_id, task, {**checkpoint, "id": canonical_id,
            "status": "failed", "completed_at": 200, "outputs": [sidecar_output],
            "error": "candidate rejected", "upstream_task_id": "failed-request-id"}, require_pending=True)
        assert failed["history"][-1]["id"] == canonical_id
        store.begin_image_generation(project_id, node_id, {"taskId": rerun_task, "count": 1},
                                     base_revision=failed["revision"])
        rerun_output = {**sidecar_output, "output_id": "output-" + "e" * 32}
        store.complete_image_generation(project_id, node_id, [rerun_output], {"id": rerun_id, "task_id": rerun_task,
            "type": "online-image", "status": "succeeded", "result_node_id": node_id, "created_at": 250,
            "completed_at": 300, "outputs": [rerun_output]}, task_id=rerun_task, require_pending=True)
        store.flush(project_id)

    history_path = project_dir / "history.json"
    before = _repair_read(history_path)
    row = next(row for row in before["records"] if row["id"] == canonical_id)
    assert not row.get("partial_generation")
    assert row["download"] == pending_download and row["outputs"][0]["output_id"] == slot["output_id"]
    canvas_path = project_dir / "canvas.json"
    canvas_before = canvas_path.read_bytes()
    assert _repair_read(canvas_path)["nodes"][0]["images"][0]["output_id"] == rerun_output["output_id"]
    expected = deepcopy(before)
    repaired = next(row["download"] for row in expected["records"] if row["id"] == canonical_id)
    repaired.update(history_id=canonical_id, status="succeeded", downloaded=1, expires_at=None,
                    remaining_seconds=None, expiry_estimated=False)
    repaired["items"] = [{**slot, "status": "succeeded", "can_retrieve": False, "error": "",
                          "remaining_seconds": None, "expiry_estimated": False,
                          "downloaded_bytes": len(body), "total_bytes": len(body)}]
    with closing(ProjectStore(root)):
        assert _repair_read(history_path) == expected
        assert canvas_path.read_bytes() == canvas_before
        assert not sidecar.exists()
        assert list(sidecar.parent.glob("generation-*.json")) == []
    committed = history_path.read_bytes()
    with closing(ProjectStore(root)):
        assert committed == history_path.read_bytes()


def test_partial_repair_641_startup_preserves_duplicate_history_authority(partial_repair_641):
    sample = partial_repair_641
    original = sample.sidecar.read_bytes()
    sample.history_path.write_text(
        '{"records":' + json.dumps(sample.history["records"]) + ',"records":[]}', encoding="utf-8",
    )
    history = sample.history_path.read_bytes()
    sample.store._recover_history_result_transitions()
    assert sample.history_path.read_bytes() == history
    assert sample.sidecar.is_file(), "duplicate history keys cannot prove the stale queue is orphaned"
    assert sample.sidecar.read_bytes() == original


def test_partial_repair_641_startup_keeps_retirement_fence_for_stale_claim(partial_repair_641):
    sample = partial_repair_641
    fence = sample.store._image_result_download_fence_path(sample.project_id, sample.stale_id)
    _repair_write(fence, {"task_id": sample.task_id})
    original = sample.sidecar.read_bytes()
    sample.store._recover_history_result_transitions()
    assert fence.is_file(), "a stale history claim still needs its retirement fence"
    assert sample.sidecar.read_bytes() == original


def test_partial_repair_641_protects_every_stale_id_in_a_mixed_pass(partial_repair_641):
    sample = partial_repair_641
    unproven_id = "generation-" + "4" * 32
    unproven_path = Path(sample.store.image_result_download_queue_path(sample.project_id, unproven_id))
    unrelated_queue = deepcopy(sample.queue)
    unrelated_queue["history_id"] = unrelated_queue["history"]["id"] = unproven_id
    assert sample.store._result_queue_matches(unrelated_queue, sample.project_id, unproven_id)
    _repair_write(unproven_path, unrelated_queue)
    before = unproven_path.read_bytes()
    sample.history["records"].append({"id": "generation-" + "5" * 32,
                                       "download": {"history_id": unproven_id}})
    sample.save()

    history = sample.store._result_download_history_by_id(sample.project)
    protected = sample.run()
    assert protected == {sample.stale_id, unproven_id}
    sample.store._cleanup_orphan_result_downloads(sample.project_id, sample.project, sample.folder, history, (),
                                                   protected=protected)
    assert not sample.sidecar.exists()
    assert unproven_path.read_bytes() == before
    assert _repair_read(sample.history_path)["records"][-1] == sample.history["records"][-1]


def test_partial_repair_641_failed_commit_protects_sidecar(partial_repair_641, monkeypatch):
    sample = partial_repair_641
    before = [path.read_bytes() for path in (sample.history_path, sample.sidecar)]

    def fail_commit(path, *_args, **_kwargs):
        assert path == sample.history_path
        raise PermissionError("fixture denies atomic commit")

    from app.services import image_partial_repair

    monkeypatch.setattr(image_partial_repair, "_write_json_atomic", fail_commit)
    assert sample.run() == {sample.stale_id}
    assert [path.read_bytes() for path in (sample.history_path, sample.sidecar)] == before


def test_partial_repair_641_does_not_rewrite_after_unlink_failure(partial_repair_641, monkeypatch):
    sample = partial_repair_641
    before = sample.sidecar.read_bytes()
    original_unlink = Path.unlink

    def fail_unlink(path, *args, **kwargs):
        if path == sample.sidecar:
            raise PermissionError("fixture denies sidecar unlink")
        return original_unlink(path, *args, **kwargs)

    with monkeypatch.context() as scoped:
        scoped.setattr(Path, "unlink", fail_unlink)
        protected = sample.run()
        assert protected == {sample.stale_id}
    assert sample.sidecar.read_bytes() == before
    committed = sample.history_path.read_bytes()
    assert _repair_read(sample.history_path)["records"][0]["download"]["status"] == "succeeded"

    def forbid_second_write(*_args, **_kwargs):
        pytest.fail("committed history should not be written again")

    from app.services import image_partial_repair

    monkeypatch.setattr(image_partial_repair, "_write_json_atomic", forbid_second_write)
    history = sample.store._result_download_history_by_id(sample.project)
    sample.store._cleanup_orphan_result_downloads(sample.project_id, sample.project, sample.folder, history, (),
                                                   protected=protected)
    assert sample.sidecar.read_bytes() == before
    assert sample.run() == set()
    sample.store._cleanup_orphan_result_downloads(sample.project_id, sample.project, sample.folder, history, ())
    assert not sample.sidecar.exists()
    assert sample.history_path.read_bytes() == committed


def test_partial_repair_641_rejects_hardlinked_sidecar(partial_repair_641, tmp_path):
    sample = partial_repair_641
    outside = tmp_path / "other-sidecar.json"
    try:
        os.link(sample.sidecar, outside)
    except OSError as exc:
        pytest.skip(f"Hard links unavailable: {exc}")
    assert sample.run() == {sample.stale_id}
    assert sample.sidecar.read_bytes() == outside.read_bytes()
    assert _repair_read(sample.history_path) == sample.history
