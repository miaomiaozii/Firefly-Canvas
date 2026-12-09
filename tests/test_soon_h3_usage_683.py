import json
from contextlib import closing
from copy import deepcopy
from pathlib import Path
from zipfile import ZipFile

import pytest

from firefly_projects import InvalidMutation, ProjectStore
from app.soon_h3_usage import HISTORY_KEYS, history_fields, merge_history_usage, parse_usage, receipt_request_key
from tests.image_test_support import rgba_png


NODE = "image-owner"
TASK = "project_img_" + "a" * 32
HISTORY = "generation-" + "b" * 32
TERMINAL = "generation-" + "c" * 32
GENERATION = "d" * 32
COUNTS = {"input_text_tokens": 8495, "input_image_tokens": 15366, "output_image_tokens": 16384}
SECOND = {"input_text_tokens": 11, "input_image_tokens": 5, "output_image_tokens": 7}


def _usage_payload(text=8495, image=15366, output=16384):
    return {"usage": {
        "generated_images": 1, "total_tokens": 40245, "input_tokens": 23861, "output_tokens": 16384,
        "input_tokens_details": {"image_tokens": image, "text_tokens": text},
        "output_tokens_details": {"image_tokens": output},
    }}


@pytest.mark.parametrize("bad", [None, True, "8495", 8495.0, -1, 2**53, float("inf")])
def test_result_usage_rejects_unsafe_priced_fields(bad):
    assert parse_usage(_usage_payload(text=bad)) is None
    assert parse_usage(_usage_payload(image=bad)) is None
    assert parse_usage(_usage_payload(output=bad)) is None


def test_price_is_derived_only_from_all_three_counters():
    assert parse_usage(_usage_payload()) == COUNTS
    assert parse_usage({"status": "COMPLETED", "metrics": _usage_payload()}) is None
    payload = _usage_payload(0, 0, 0)
    assert parse_usage(payload) == dict.fromkeys(COUNTS, 0)
    del payload["usage"]["input_tokens_details"]["text_tokens"]
    assert parse_usage(payload) is None
    fields = history_fields("fal", 1)
    fields["h3_usage_observations"]["0"] = {"request_key": "f" * 64, "usage": COUNTS}
    fields["h3_usage_estimate"]["estimated_cost_usd"] = 1
    assert merge_history_usage(None, fields)["h3_usage_estimate"] == {
        "pricing_version": "soon-h3-v1", "status": "known", "known_candidates": 1, "total_candidates": 1,
        "estimated_cost_usd": 0.1048467, **COUNTS,
    }


def _estimate(row, state):
    status, known, amount, counts = {
        "unknown": ("unknown", 0, None, dict.fromkeys(COUNTS)),
        "partial": ("partial", 1, None, dict.fromkeys(COUNTS)),
        "known": ("known", 2, 0.1049061, {k: COUNTS[k] + SECOND[k] for k in COUNTS}),
    }[state]
    assert row["h3_usage_estimate"] == {
        "pricing_version": "soon-h3-v1", "status": status, "known_candidates": known, "total_candidates": 2,
        "estimated_cost_usd": amount, **counts,
    }


def _observation(project, index, slot, usage, *, task=TASK):
    fields = history_fields(slot.get("channel", "fal"), 2)
    key = receipt_request_key(project, task, index, slot)
    assert key and len(key) == 64
    fields["h3_usage_observations"][str(index)] = {"request_key": key, "usage": usage}
    return fields


def _setup(store, *, channel=None, task=TASK, agent_owner=None):
    project = store.create_project("H3 usage fixture")["id"]
    store.apply_mutations(project, [{"op": "upsert_node", "node": {"id": NODE, "type": "smart-image"}}], base_revision=0)
    record = {"id": HISTORY, "task_id": task, "result_node_id": NODE, "type": "online-image", "outputs": [],
              "request_payload": {"n": 2}, "created_at": 1, **(agent_owner or {})}
    store.begin_image_generation(project, NODE, {"taskId": task, "kind": "image", "count": 2,
                                 **(agent_owner or {})}, base_revision=1)
    slots = {str(i): {"soon_h3": True, "fal": True, "identity": "bound-account", "task_id": f"private-request-{i}",
                      **({"channel": channel} if channel else {})} for i in range(2)}
    receipt = {"kind": "image-poll-v1", "history_id": HISTORY, "slots": slots,
               **({"agent_owner": agent_owner} if agent_owner else {})}
    assert store.attach_media_generation_provider_task(project, task, receipt)["nodes"][0]["pendingTasks"][0]["provider_task"] == receipt
    return project, record, receipt


def _output(store, project):
    asset = store.import_media(project, rgba_png((20, 50, 100, 255)), "fixture.png", "image/png")
    return {"asset_id": asset["asset_id"], "kind": "image", "output_id": "output-" + "e" * 32}


def _row(canvas, id=HISTORY):
    return next(record for record in canvas["history"] if record["id"] == id)


def _disk_records(store, project):
    return json.loads((store.root / project / "history.json").read_text(encoding="utf-8"))["records"]


@pytest.mark.parametrize("detached", [False, True])
def test_checkpoints_failure_and_queue_completion_keep_canonical_siblings(tmp_path, detached):
    with closing(ProjectStore(tmp_path / "projects")) as store:
        project, base, receipt = _setup(store, channel="media")
        slots = receipt["slots"]
        download = {"status": "generated_pending_download", "items": []}
        stale = {**base, **_observation(project, 1, slots["1"], SECOND)}
        checkpoint = store.checkpoint_image_result_download(project, NODE, TASK, stale, GENERATION, download)
        _estimate(_row(checkpoint), "partial")
        zero = _observation(project, 0, slots["0"], COUNTS)
        checkpoint = store.checkpoint_image_result_download(project, NODE, TASK, {**base, **zero}, GENERATION, download)
        _estimate(_row(checkpoint), "known")
        late = _observation(project, 0, {**slots["0"], "task_id": "different"}, SECOND)
        failed = store.publish_image_result_download(project, NODE, TASK, HISTORY, GENERATION, [],
            {**download, "status": "download_failed", "error": "offline fixture"}, generation_failure=late)
        assert _row(failed)["status"] == "download_failed"
        assert _row(failed)["h3_usage_observations"] == zero["h3_usage_observations"] | stale["h3_usage_observations"]
        if detached:
            store.apply_mutations(project, [{"op": "remove_node", "node_id": NODE}],
                                  base_revision=failed["revision"], force_empty=True)
        final = store.complete_image_result_download(project, NODE, TASK, HISTORY, GENERATION, [_output(store, project)],
            {**stale, "completed_at": 2, "download": {**download, "status": "succeeded"}})
        assert _row(final)["status"] == "succeeded"
        assert _row(final)["h3_channel"] == "media"
        _estimate(_row(final), "known")
        assert _disk_records(store, project)[0]["h3_usage_observations"] == _row(checkpoint)["h3_usage_observations"]


@pytest.mark.parametrize("submission_unknown", [True, False])
def test_recovery_enriches_replaced_history_without_settlement(tmp_path, submission_unknown):
    root = tmp_path / "projects"
    with closing(ProjectStore(root)) as store:
        project, base, receipt = _setup(store)
        slots = receipt["slots"]
        prior = _observation(project, 0, slots["0"], None)
        output = _output(store, project)
        progress = {**base, **prior, "status": "running", "outputs": [output]}
        partial = store.complete_image_generation(project, NODE, [output], progress, task_id=TASK, require_pending=True, partial=True)
        _estimate(_row(partial), "unknown")
        second = _observation(project, 1, slots["1"], SECOND)
        failed = store.fail_image_generation(project, NODE, TASK, {**base, **second, "id": TERMINAL,
            "status": "failed", "submission_unknown": submission_unknown, "bound_image_poll": True,
            "image_poll": receipt}, require_pending=True)
        assert [r["id"] for r in failed["history"]] == [TERMINAL]
        assert _row(failed, TERMINAL)["outputs"] == progress["outputs"]
        _estimate(_row(failed, TERMINAL), "partial")
        incoming = _observation(project, 0, slots["0"], COUNTS)
        recovered = store.merge_image_generation_usage(project, NODE, TASK, HISTORY, 0, incoming)
        _estimate(_row(recovered, TERMINAL), "known")
        assert recovered["revision"] == failed["revision"]
        assert recovered["nodes"] == failed["nodes"]
        assert {k: v for k, v in _row(recovered, TERMINAL).items() if k not in HISTORY_KEYS} == {
            k: v for k, v in _row(failed, TERMINAL).items() if k not in HISTORY_KEYS}
        for replay in (prior, _observation(project, 0, slots["0"], SECOND), incoming):
            assert store.merge_image_generation_usage(project, NODE, TASK, HISTORY, "0", replay) == recovered
        assert len(_disk_records(store, project)) == 1
        store.flush(project)
    with closing(ProjectStore(root)) as store:
        _estimate(_row(store.canvas(project), TERMINAL), "known")
        stale = {**base, **prior, "id": TERMINAL, "status": "succeeded", "image_poll": None, "submission_unknown": False}
        result = store.complete_image_generation(project, NODE, [output], stale, task_id=TASK, append_recovered=True)
        assert "image_poll" not in _row(result, TERMINAL)
        _estimate(_row(result, TERMINAL), "known")
        _estimate(stale, "known")


@pytest.mark.parametrize("mismatch", ["node", "task", "history", "index", "key", "channel", "agent_guard", "retired"])
def test_metadata_write_requires_live_receipt_owner(tmp_path, mismatch):
    with closing(ProjectStore(tmp_path / "projects")) as store:
        task = "agent_img_fixture" if mismatch == "agent_guard" else TASK
        owner = {"op_id": "op_fixture", "source_node_id": "agent-owner"} if mismatch == "agent_guard" else None
        project, base, receipt = _setup(store, task=task, agent_owner=owner)
        failed = store.fail_image_generation(project, NODE, task, {**base, **history_fields("fal", 2), "id": TERMINAL,
            "status": "failed", "submission_unknown": True, "bound_image_poll": True,
            "image_poll": receipt}, require_pending=True)
        args = [project, NODE, task, HISTORY, 0, _observation(project, 0, receipt["slots"]["0"], COUNTS, task=task)]
        if mismatch in {"node", "task", "history", "index"}:
            offset = {"node": 1, "task": 2, "history": 3, "index": 4}[mismatch]
            args[offset] = 1 if mismatch == "index" else "not-the-owner"
        elif mismatch == "key":
            args[5]["h3_usage_observations"]["0"]["request_key"] = "f" * 64
        elif mismatch == "channel":
            args[5]["h3_channel"] = "media"
        elif mismatch == "retired":
            store.delete_history_record(project, TERMINAL, base_revision=failed["revision"])
        before = _disk_records(store, project)
        with pytest.raises(InvalidMutation):
            store.merge_image_generation_usage(*args)
        assert _disk_records(store, project) == before
        if mismatch == "agent_guard":
            with store._lock:
                store._agent_generation_tasks[(project, owner["op_id"])] = {task}
                _estimate(_row(store.merge_image_generation_usage(*args), TERMINAL), "partial")


def test_pending_usage_is_fenced_by_project_and_current_dispatch_slot(tmp_path):
    with closing(ProjectStore(tmp_path / "projects")) as store:
        project, base, receipt = _setup(store)
        other_project, _, _ = _setup(store)
        slots = receipt["slots"]
        checkpoint = store.checkpoint_image_result_download(project, NODE, TASK,
            {**base, **history_fields("fal", 2)}, GENERATION, {"status": "generated_pending_download", "items": []})
        first = _observation(project, 0, slots["0"], COUNTS)
        incoming = deepcopy(first)
        incoming["h3_usage_observations"].update(_observation(project, 1, slots["1"], SECOND)["h3_usage_observations"])
        observed = store.merge_image_generation_usage(project, NODE, TASK, HISTORY, 0, incoming)
        assert observed["revision"] == checkpoint["revision"]
        assert observed["nodes"] == checkpoint["nodes"]
        assert _row(observed)["h3_usage_observations"] == first["h3_usage_observations"]
        _estimate(_row(observed), "partial")
        with pytest.raises(InvalidMutation, match="候选收据"):
            store.merge_image_generation_usage(project, NODE, TASK, HISTORY, 1,
                _observation(other_project, 1, slots["1"], SECOND))
        store.attach_media_generation_provider_task(project, TASK, {**receipt, "slots": {**slots, "1": {"settled": True}}})
        with pytest.raises(InvalidMutation, match="候选收据"):
            store.merge_image_generation_usage(project, NODE, TASK, HISTORY, 1, _observation(project, 1, slots["1"], SECOND))
        _estimate(_disk_records(store, project)[0], "partial")


def test_canvas_history_cannot_mint_or_overwrite_usage(tmp_path):
    with closing(ProjectStore(tmp_path / "projects")) as store:
        project, base, _ = _setup(store)
        failed = store.fail_image_generation(project, NODE, TASK, {**base, **history_fields("fal", 2), "status": "failed"},
                                              require_pending=True)
        forged = {**base, **history_fields("media", 1)}
        store.apply_mutations(project, [{"op": "set_canvas_meta", "history": [forged,
            {**deepcopy(forged), "id": "fabricated-history", "task_id": "fabricated-task"}]}], base_revision=failed["revision"])
        canvas = store.canvas(project)
        assert _row(canvas)["h3_channel"] == "fal"
        _estimate(_row(canvas), "unknown")
        assert not set(HISTORY_KEYS).intersection(_row(canvas, "fabricated-history"))


def _private_download_setup(store, *, task=TASK, agent_owner=None, implicit=False):
    project, base, receipt = _setup(store, task=task, agent_owner=agent_owner)
    download = {"status": "generated_pending_download", "history_id": HISTORY, "items": []}
    queue = {"project_id": project, "history_id": HISTORY, "task_id": task, "node_id": NODE,
             "generation": GENERATION, "projects_identity": store.image_result_download_projects_identity(),
             "history": base, "items": []}
    expected = []
    for index, slot in enumerate(receipt["slots"].values()):
        item_id = str(index + 1) * 32
        request_id = slot["task_id"]
        urls = {"status": f"https://poll.example.invalid/{index}?signature=private-q-{index}",
                "result": f"https://poll.example.invalid/{index}/data?signature=private-r-{index}"}
        args = (project, NODE, task, HISTORY, GENERATION, item_id, request_id)
        store.save_h3_result_download_receipt(project, NODE, task, HISTORY, request_id, str(index), slot, urls)
        with pytest.raises(InvalidMutation):
            store.load_h3_result_download_receipt(*args)
        expected.append((args, {"candidate_index": index, "slot": slot, "urls": urls}))
        public = {"id": item_id, "index": index, "output_id": "output-" + item_id}
        download["items"].append(public)
        queue["items"].append({**public, "upstream_task_id": request_id, "upstream_output_index": 0,
                               "url": "https://asset.example.invalid/original", "status": "pending",
                               **({} if implicit else {"candidate_index": index})})
        if implicit:
            break
    path = Path(store.image_result_download_queue_path(project, HISTORY))
    path.write_text(json.dumps(queue), encoding="utf-8")
    canvas = store.checkpoint_image_result_download(project, NODE, task, {**base, **history_fields("fal", 2)},
                                                    GENERATION, download)
    return project, canvas, path, expected


def test_private_h3_download_receipt_survives_detachment_undo_and_restart(tmp_path):
    root = tmp_path / "projects"
    with closing(ProjectStore(root)) as store:
        project, canvas, path, expected = _private_download_setup(store)
        receipts = list(path.parent.glob(".h3-receipt-*.json"))
        assert len(receipts) == 2
        assert all(not any(value in sidecar.name for value in (project, TASK, HISTORY, "private-request"))
                   for sidecar in receipts)
        assert "signature=private-" not in json.dumps(_disk_records(store, project))
        archive = tmp_path / "portable.fly"
        store.export_fly_to(project, archive)
        with ZipFile(archive) as bundle:
            assert not any("private-result-downloads" in name for name in bundle.namelist())
            assert all(b"signature=private-" not in bundle.read(name) for name in bundle.namelist())
        assert not set(HISTORY_KEYS).intersection(_row(store.canvas(store.import_fly(archive)["id"])))
        for args, value in expected:
            assert store.load_h3_result_download_receipt(*args) == value
        detached = store.apply_mutations(project, [{"op": "remove_node", "node_id": NODE}],
                                         base_revision=canvas["revision"], force_empty=True)
        first, value = expected[0]
        assert store.load_h3_result_download_receipt(*first) == value
        deleted = store.delete_history_record(project, HISTORY, base_revision=detached["revision"])
        assert all(sidecar.exists() for sidecar in receipts)
        with pytest.raises(InvalidMutation):
            store.load_h3_result_download_receipt(*first)
        restored = store.restore_history_record(project, deleted["history_undo_id"], base_revision=deleted["revision"])
        generation = _row(restored)["download_generation"]
        assert generation != GENERATION
        with pytest.raises(InvalidMutation):
            store.load_h3_result_download_receipt(*first)
        args = (*first[:4], generation, *first[5:])
        assert store.load_h3_result_download_receipt(*args) == value
        store.flush(project)
    with closing(ProjectStore(root)) as store:
        assert store.load_h3_result_download_receipt(*args) == value


def test_private_h3_download_receipt_requires_the_selected_live_slot(tmp_path):
    with closing(ProjectStore(tmp_path / "projects")) as store:
        project, _, path, expected = _private_download_setup(store)
        first, value = expected[0]
        second, _ = expected[1]
        queue = json.loads(path.read_text(encoding="utf-8"))
        for offset, wrong in {0: store.create_project("Other project")["id"], 1: "other-node", 2: "other-task",
                              3: TERMINAL, 4: "e" * 32, 5: second[5], 6: second[6]}.items():
            args = (*first[:offset], wrong, *first[offset + 1:])
            with pytest.raises(InvalidMutation):
                store.load_h3_result_download_receipt(*args)
        for item in ({"index": 1}, {"candidate_index": 1}, {"upstream_task_id": None}):
            changed = deepcopy(queue)
            changed["items"][0].update(item)
            path.write_text(json.dumps(changed), encoding="utf-8")
            with pytest.raises(InvalidMutation):
                store.load_h3_result_download_receipt(*first)
        path.write_text(json.dumps(queue), encoding="utf-8")
        assert store.load_h3_result_download_receipt(*first) == value

        sidecars = [(p, json.loads(p.read_text(encoding="utf-8"))) for p in path.parent.glob(".h3-receipt-*.json")]
        sidecar, original = next((p, r) for p, r in sidecars if r["request_id"] == first[-1])
        for field in ("project_id", "node_id", "task_id", "history_id", "request_id"):
            sidecar.write_text(json.dumps({**original, field: "other"}), encoding="utf-8")
            with pytest.raises(InvalidMutation):
                store.load_h3_result_download_receipt(*first)
        sidecar.unlink()
        with pytest.raises(InvalidMutation):
            store.load_h3_result_download_receipt(*first)


def test_private_h3_download_receipt_allows_the_queue_bound_terminal_agent(tmp_path):
    with closing(ProjectStore(tmp_path / "projects")) as store:
        task = "agent_img_fixture"
        owner = {"op_id": "op_fixture", "source_node_id": "agent-owner"}
        project, canvas, _, expected = _private_download_setup(store, task=task, agent_owner=owner, implicit=True)
        args, value = expected[0]
        receipt = canvas["nodes"][0]["pendingTasks"][0]["provider_task"]
        assert store.load_h3_result_download_receipt(*args) == value
        prior = _row(canvas)
        terminal = store.fail_image_generation(project, NODE, task,
            {**prior, "status": "timeout", "submission_unknown": True, "image_poll": receipt}, require_pending=True)
        assert not terminal["nodes"][0].get("pendingTasks")
        assert store.load_h3_result_download_receipt(*args) == value
        store.fail_image_generation(project, NODE, task,
            {**_row(terminal), "submission_unknown": False}, require_pending=False)
        with pytest.raises(InvalidMutation):
            store.load_h3_result_download_receipt(*args)
