import asyncio
import json
import re
import shutil
import subprocess
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

import main
from app.routers import api_agent_tools
from app.services import agent_confirmation
from app.services.agent_ops_context import agent_ops_scope
from app.services.agent_ops_store import list_operations
from app.services.agent_ops_undo import undo_ops
from firefly_opsdb import OpsDb
from firefly_projects import ProjectStore, RevisionConflict


@pytest.fixture
def star_568_store(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path / "projects", snapshot_delay=60)
    monkeypatch.setattr(main, "FIREFLY_PROJECT_STORE", store)
    try:
        pid = store.create_project("media star isolated")["id"]
        asset_a, asset_b, asset_c = (
            store.import_media(pid, name.encode(), f"{name}.png", "image/png")["asset_id"]
            for name in ("a", "b", "c")
        )
        broadcast = AsyncMock()
        monkeypatch.setattr(main.manager, "broadcast_canvas_updated", broadcast)
        yield store, pid, (asset_a, asset_b, asset_c), broadcast
    finally:
        store.close()


def _star_568_nodes(store, pid):
    return {node["id"]: node for node in store.canvas(pid)["nodes"]}


def _star_568_seed(store, pid, *nodes):
    actor = {"id": "star-agent", "type": "smart-agent", "autonomy": "autonomous"}
    store.apply_mutations(pid, [{"op": "upsert_node", "node": node} for node in (actor, *nodes)],
                          base_revision=store.canvas(pid)["revision"])
    store.flush(pid)


def _star_568_card(node_id, *images, owned=True, **fields):
    return {
        "id": node_id, "type": "smart-image", "title": f"Card {node_id}",
        "images": [image if isinstance(image, dict) else {"asset_id": image} for image in images],
        **({"createdBy": "agent", "agentNodeId": "star-agent"} if owned else {}), **fields,
    }


def _star_568_item(node_id, asset_id, starred=True):
    return {"node_id": node_id, "asset_id": asset_id, "starred": starred}


def _star_568_call(pid, items, actor="star-agent"):
    from app.services.agent_media_star import media_star_core

    args = {"items": items}
    with agent_ops_scope(project_id=pid, agent_node_id=actor, turn_id="star-turn",
                         tool="media.star", args=args):
        return asyncio.run(media_star_core(pid, args))


def _star_568_ui_nodes(nodes, items):
    source = (Path(__file__).resolve().parents[1] / "static/js/canvas-media-history.js").read_text("utf-8")
    functions = "\n".join(re.search(rf"^function {name}\([^\n]*\)\{{.*?^\}}", source, re.M | re.S)[0]
                          for name in ("setMarkedImage", "syncNodeCuratedFromMarks"))
    stub = """
        const {nodes, items} = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
        const canvasState = {nodes};
        const marked = [];
        const getMarkedAssetIds = () => marked;
        const beginMediaHumanEdit = () => null;
        const pushUndo = () => {};
        const canvasCore = {finishSmartHumanEdit: () => true, render() {}, scheduleSave() {}};
        const finalizePendingCanvasUndo = () => {};
        const renderSmartMarkedPanel = () => {};
        const syncMarkedImageButtons = () => {};
    """
    run = """
        for (const {asset_id, starred} of items) setMarkedImage(asset_id, starred);
        process.stdout.write(JSON.stringify(nodes));
    """
    node = shutil.which("node")
    assert node, "Node.js is required to check the actual media star UI handlers"
    proc = subprocess.run([node, "-e", stub + functions + run], check=True, encoding="utf-8",
                          input=json.dumps({"nodes": nodes, "items": items}), capture_output=True, timeout=15)
    return json.loads(proc.stdout)


def test_media_star_568_matches_extracted_ui_for_all_asset_occurrences(star_568_store):
    store, pid, (a, b, c), broadcast = star_568_store
    keep_b = {"asset_id": b, "marked": True, "alias": "keep me"}
    _star_568_seed(
        store, pid,
        _star_568_card("first", {"asset_id": a, "marked": True}, {"asset_id": a, "marked": False},
                       keep_b, curated=True),
        _star_568_card("other", {"asset_id": a, "marked": True}, {"asset_id": a, "marked": False},
                       {"asset_id": c, "marked": False}, curated=True),
        _star_568_card("third", a, {"asset_id": c, "marked": False}, curated=False),
        _star_568_card("unrelated", {"asset_id": b, "marked": False}),
        _star_568_card("already", {"asset_id": a, "marked": True}, curated=True),
    )
    before = store.canvas(pid)["nodes"]
    snapshots = [
        [_star_568_item("first", a), _star_568_item("other", a)],
        [_star_568_item("other", a, False), _star_568_item("third", c, False)],
        [_star_568_item("first", b, False), _star_568_item("third", c)],
    ]
    for items, ids in zip(snapshots, [["first", "other", "third"], ["already", "first", "other", "third"],
                                     ["first", "other", "third"]]):
        expected = _star_568_ui_nodes(before, items)
        result = _star_568_call(pid, items)
        assert result["success"] and result["items"] == items
        assert result["touched_node_ids"] == ids
        assert store.canvas(pid)["nodes"] == expected
        assert broadcast.await_args.kwargs["touched_node_ids"] == ids
        before = expected
    assert len(list_operations(OpsDb(store.root), pid)) == len(snapshots)


def test_media_star_568_validation_and_noop_are_atomic(star_568_store):
    store, pid, (a, b, c), broadcast = star_568_store
    _star_568_seed(store, pid, _star_568_card("first", a), _star_568_card("second", a, b))
    before = store.canvas(pid)
    disk_before = (store.root / pid / "canvas.json").read_bytes()
    good = _star_568_item("first", a)
    db = OpsDb(store.root)
    cases = [
        ([], "INVALID_ARGUMENT"), ([good] * 201, "INVALID_ARGUMENT"),
        ([good, _star_568_item("second", b, 1)], "INVALID_ARGUMENT"),
        ([good, {**_star_568_item("second", b), "extra": 1}], "INVALID_ARGUMENT"),
        ([good, good], "INVALID_ARGUMENT"),
        ([good, _star_568_item("second", a, False)], "INVALID_ARGUMENT"),
        ([good, _star_568_item("missing", b)], "NODE_NOT_FOUND"),
        ([good, _star_568_item("first", b)], "ASSET_NOT_FOUND"),
        ([good, _star_568_item("second", c)], "ASSET_NOT_FOUND"),
    ]
    for items, code in cases:
        with pytest.raises(HTTPException) as rejected:
            _star_568_call(pid, items)
        assert rejected.value.detail["code"] == code
    with pytest.raises(HTTPException) as rejected:
        _star_568_call(pid, [good], actor="missing-agent")
    assert rejected.value.detail["code"] == "NODE_NOT_FOUND"
    noop = [_star_568_item("first", a, False)]
    assert _star_568_call(pid, noop) == {"success": True, "items": noop}
    assert store.canvas(pid) == before
    assert (store.root / pid / "canvas.json").read_bytes() == disk_before
    assert list_operations(db, pid) == []
    broadcast.assert_not_awaited()


def test_media_star_568_stale_output_file_rejects_entire_batch(star_568_store):
    store, pid, (a, b, _), broadcast = star_568_store
    _star_568_seed(store, pid, _star_568_card("first", a, b))
    Path(store.media_record(pid, b)["path"]).unlink()
    project = store.root / pid
    documents = {path: path.read_bytes() for path in (project / "canvas.json", project / "media/index.json")}
    with pytest.raises(HTTPException) as rejected:
        _star_568_call(pid, [_star_568_item("first", a), _star_568_item("first", b)])
    assert rejected.value.detail["code"] == "ASSET_NOT_FOUND"
    assert rejected.value.detail["details"] == {"node_id": "first", "asset_id": b}
    assert all(path.read_bytes() == contents for path, contents in documents.items())
    assert list_operations(OpsDb(store.root), pid) == []
    broadcast.assert_not_awaited()


def test_media_star_568_manual_gate_displays_fanout_including_owned(star_568_store, monkeypatch):
    store, pid, (a, b, _), broadcast = star_568_store
    _star_568_seed(store, pid, _star_568_card("owned", a, b),
                   _star_568_card("foreign", a, a, owned=False, createdBy="agent", agentNodeId="other"),
                   _star_568_card("touched", a, userTouchedAt=17),
                   _star_568_card("already", {"asset_id": a, "marked": True}, owned=False, curated=True))
    before = store.canvas(pid)
    items = [_star_568_item("owned", a), _star_568_item("owned", b)]

    async def decide(project, actor, tool, params, message, _timeout, **options):
        assert (project, actor, tool) == (pid, "star-agent", "media.star")
        assert options["allow_automatic"] is False
        assert options["prepared_target_node_ids"] == ["foreign", "owned", "touched"]
        assert [row["node_id"] for row in params["targets"]] == ["foreign", "owned", "touched"]
        assert all(title in message for title in ("Card foreign", "Card owned", "Card touched"))
        assert params["items"] == items
        assert store.canvas(pid) == before
        return {"approved": True}

    confirmation = AsyncMock(side_effect=decide)
    monkeypatch.setattr(api_agent_tools, "request_confirmation_core", confirmation)
    result = _star_568_call(pid, items)
    confirmation.assert_awaited_once()
    assert result["touched_node_ids"] == ["foreign", "owned", "touched"]
    [op] = list_operations(OpsDb(store.root), pid)
    assert op["op_id"] == result["op_id"]
    assert op["tool"] == "media.star"
    assert [call.kwargs["phase"] for call in broadcast.await_args_list] == ["start", "end"]
    assert undo_ops(store, pid, op_id=op["op_id"])["reverted"] == [op["op_id"]]
    assert store.canvas(pid)["nodes"] == before["nodes"]


@pytest.mark.parametrize("drift", ("new_node", "new_occurrence", "selected_mark", "newly_protected"))
def test_media_star_568_approval_cannot_authorize_changed_intent(star_568_store, monkeypatch, drift):
    store, pid, (a, b, _), broadcast = star_568_store
    _star_568_seed(store, pid, _star_568_card("owned", a, b), _star_568_card("human", a, owned=False))
    observed = None

    async def decide(*args, **kwargs):
        nonlocal observed
        nodes = _star_568_nodes(store, pid)
        if drift == "new_node":
            node = _star_568_card("new", a, owned=False)
        elif drift == "new_occurrence":
            node = nodes["human"]
            node["images"].append({"asset_id": a})
        elif drift == "selected_mark":
            node = nodes["human"]
            node["images"][0]["marked"] = True
        else:
            node = nodes["owned"]
            node["userTouchedAt"] = 24
        store.apply_mutations(pid, [{"op": "upsert_node", "node": node}],
                              base_revision=store.canvas(pid)["revision"])
        store.flush(pid)
        observed = store.canvas(pid)
        return {"approved": True}

    monkeypatch.setattr(api_agent_tools, "request_confirmation_core", decide)
    with pytest.raises(HTTPException) as rejected:
        _star_568_call(pid, [_star_568_item("owned", a)])
    assert rejected.value.detail["code"] == "CONFIRM_STALE"
    assert store.canvas(pid) == observed
    assert list_operations(OpsDb(store.root), pid) == []
    broadcast.assert_not_awaited()


@pytest.mark.parametrize("reply", ("rejected", "pending"))
def test_media_star_568_unapproved_never_writes(star_568_store, monkeypatch, reply):
    store, pid, (a, _, _), broadcast = star_568_store
    _star_568_seed(store, pid, _star_568_card("human", a, owned=False))
    decision = {"approved": False, "reason": reply, "code": "CONFIRM_PENDING", "confirm_id": "star-confirm"}
    monkeypatch.setattr(api_agent_tools, "request_confirmation_core", AsyncMock(return_value=decision))
    before = store.canvas(pid)
    if reply == "rejected":
        with pytest.raises(HTTPException) as rejected:
            _star_568_call(pid, [_star_568_item("human", a)])
        assert rejected.value.detail["code"] == "CONFIRM_REJECTED"
        assert rejected.value.detail["retryable"] is False
    else:
        assert _star_568_call(pid, [_star_568_item("human", a)]) == decision
    assert store.canvas(pid) == before
    assert list_operations(OpsDb(store.root), pid) == []
    broadcast.assert_not_awaited()


def test_media_star_568_real_cas_retries_then_native_undo_preserves_human_write(star_568_store, monkeypatch):
    store, pid, (a, b, c), broadcast = star_568_store
    _star_568_seed(store, pid, _star_568_card("owned", a, b, {"asset_id": c, "marked": True}, curated=True),
                   _star_568_card("human", b, owned=False))
    before = _star_568_nodes(store, pid)
    apply_mutations = store.apply_mutations
    attempts = []
    human_state = {}

    def race(project, mutations, *, base_revision, **options):
        attempts.append(base_revision)
        if len(attempts) == 1:
            human_state.update(_star_568_nodes(store, pid))
            human_state["owned"]["images"][1]["marked"] = True
            human_state["owned"]["title"] = "Human title"
            human_state["human"]["images"][0]["marked"] = True
            human_state["human"]["curated"] = True
            apply_mutations(pid, [{"op": "upsert_node", "node": human_state[key]} for key in ("owned", "human")],
                            base_revision=base_revision)
            store.flush(pid)
            with pytest.raises(RevisionConflict):
                apply_mutations(project, mutations, base_revision=base_revision, **options)
        return apply_mutations(project, mutations, base_revision=base_revision, **options)

    monkeypatch.setattr(store, "apply_mutations", race)
    result = _star_568_call(pid, [_star_568_item("owned", a)])
    monkeypatch.setattr(store, "apply_mutations", apply_mutations)
    assert attempts == list(range(attempts[0], attempts[0] + 2))
    expected = deepcopy(human_state)
    expected["owned"]["images"][0]["marked"] = True
    assert _star_568_nodes(store, pid) == expected
    assert before["owned"]["images"][1].get("marked") is None
    [op] = list_operations(OpsDb(store.root), pid)
    assert result["op_id"] == op["op_id"]
    assert op["touched_node_ids"] == ["owned"]
    [old], [new] = op["before"], op["after"]
    assert old["path"] == new["path"] == ["images"]
    assert old["before"]["value"] == human_state["owned"]["images"]
    assert new["after"]["value"] == expected["owned"]["images"]
    assert [(call.kwargs["phase"], call.kwargs["touched_node_ids"]) for call in broadcast.await_args_list
            ] == [("start", ["owned"]), ("end", ["owned"])]
    assert undo_ops(store, pid, op_id=op["op_id"])["reverted"] == [op["op_id"]]
    assert _star_568_nodes(store, pid) == human_state
    disk = json.loads((store.root / pid / "canvas.json").read_text("utf-8"))
    assert {node["id"]: node for node in disk["nodes"]} == human_state


@pytest.mark.parametrize("drift", ("other_image", "added_target", "newly_protected"))
def test_media_star_568_admission_rebases_only_the_approved_intents(star_568_store, monkeypatch, drift):
    store, pid, (a, b, _), broadcast = star_568_store
    _star_568_seed(store, pid, _star_568_card("owned", a),
                   _star_568_card("human", a, b, userTouchedAt=17))
    original_broadcast = api_agent_tools._broadcast_canvas_updated
    waiter = None
    human_state = None

    async def approve(*args, **kwargs):
        nonlocal waiter
        origin = SimpleNamespace(valid=lambda: True, session=SimpleNamespace(project_id=pid, node_id="star-agent"))
        waiter = agent_confirmation.WaitingOperation(origin)
        waiter.snapshot = store.canvas(pid)
        agent_confirmation._current.set(waiter)
        return {"approved": True}

    async def concurrent_mark(project, **event):
        nonlocal human_state
        if event["phase"] == "start":
            assert waiter.admitted
            nodes = _star_568_nodes(store, pid)
            if drift == "added_target":
                node = _star_568_card("new", a, owned=False)
            elif drift == "newly_protected":
                node = nodes["owned"]
                node["userTouchedAt"] = 31
            else:
                node = nodes["human"]
                node["images"][1]["marked"] = True
                node["curated"] = True
                node["userTouchedAt"] = 31
            store.apply_mutations(pid, [{"op": "upsert_node", "node": node}],
                                  base_revision=store.canvas(pid)["revision"])
            store.flush(pid)
            human_state = _star_568_nodes(store, pid)
        await original_broadcast(project, **event)

    monkeypatch.setattr(api_agent_tools, "request_confirmation_core", approve)
    monkeypatch.setattr(api_agent_tools, "_broadcast_canvas_updated", concurrent_mark)
    items = [_star_568_item("owned", a)]
    db = OpsDb(store.root)
    if drift == "other_image":
        result = _star_568_call(pid, items)
        assert result["touched_node_ids"] == ["human", "owned"]
        [operation] = list_operations(db, pid)
        assert undo_ops(store, pid, op_id=operation["op_id"])["reverted"] == [result["op_id"]]
    else:
        with pytest.raises(HTTPException) as rejected:
            _star_568_call(pid, items)
        assert rejected.value.detail["code"] == "CONFIRM_STALE"
        assert list_operations(db, pid) == []
        assert broadcast.await_args.kwargs["touched_node_ids"] == []
    assert [call.kwargs["phase"] for call in broadcast.await_args_list] == ["start", "end"]
    assert human_state and _star_568_nodes(store, pid) == human_state


def test_media_star_568_native_undo_refuses_to_clobber_a_later_human_mark(star_568_store):
    store, pid, (a, b, _), _broadcast = star_568_store
    _star_568_seed(store, pid, _star_568_card("owned", a, b))
    result = _star_568_call(pid, [_star_568_item("owned", a)])
    node = _star_568_nodes(store, pid)["owned"]
    node["images"][1]["marked"] = True
    store.apply_mutations(pid, [{"op": "upsert_node", "node": node}], base_revision=store.canvas(pid)["revision"])
    store.flush(pid)
    assert undo_ops(store, pid, op_id=result["op_id"])["status"] == "conflict"
    assert _star_568_nodes(store, pid)["owned"] == node
