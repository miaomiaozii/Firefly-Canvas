"""#558 layout through ASGI, the real ProjectStore and the operation journal."""
import json

import pytest
from fastapi.testclient import TestClient

import main
from app.project_sessions import register_project_session, unregister_project_session
from app.services.agent_node_state import ownership_fields
from firefly_projects import ProjectStore


class Layout558Canvas:
    def __init__(self, store, client, pid):
        self.store, self.client, self.pid = store, client, pid
        self.url = f"/api/projects/{pid}"
        self.headers = {"X-Agent-Project": pid}

    def snapshot(self):
        return self.store.canvas(self.pid)

    def nodes(self):
        return {node["id"]: node for node in self.snapshot()["nodes"]}

    def write(self, *nodes):
        self.store.apply_mutations(self.pid, [{"op": "upsert_node", "node": n} for n in nodes],
                                   base_revision=self.snapshot()["revision"])

    def mcp(self, tool, args, actor="actor"):
        reply = self.client.post(f"/api/mcp?project={self.pid}&node={actor}", json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": f"canvas.{tool}", "arguments": args},
        })
        assert reply.status_code == 200, reply.text
        return reply.json()["result"]

    def rest(self, tool, args):
        return self.client.post(f"{self.url}/canvas/{tool}?agent_node_id=actor", json=args, headers=self.headers)

    def create_cards(self, *titles, actor="actor", **position):
        ids = []
        for title in titles:
            result = self.mcp("create_node", {"type": "smart-prompt", "title": title, **position}, actor)
            assert not result.get("isError"), result
            ids.append(json.loads(result["content"][0]["text"])["node_id"])
        return ids

    def assert_already_in_position(self, tool, args, before):
        ops = self.client.get(f"{self.url}/ops").json()
        reply = self.rest(tool, args)
        assert reply.status_code == 400, reply.text
        error = reply.json()["detail"]
        assert error["code"] == "INVALID_ARGUMENT"
        assert error["details"]["skipped"] == [{"id": i, "reason": "ALREADY_IN_POSITION"} for i in args["node_ids"]]
        assert "无需重试" in error["hint"]
        assert self.snapshot() == before
        assert self.client.get(f"{self.url}/ops").json() == ops

    def assert_undo(self, tool, result, before, touched):
        assert set(result["touched_node_ids"]) == set(touched)
        operations = self.client.get(f"{self.url}/ops").json()["operations"]
        [op] = [op for op in operations if op["tool"] == f"canvas.{tool}"]
        assert op["op_id"] == result["op_id"]
        assert set(op["touched_node_ids"]) == set(touched)
        undo = self.client.post(f"{self.url}/ops/undo", json={"op_id": result["op_id"]}, headers=self.headers)
        assert undo.status_code == 200, undo.text
        assert undo.json()["reverted"] == [result["op_id"]]
        after = self.snapshot()
        assert {n["id"]: n for n in after["nodes"]} == {n["id"]: n for n in before["nodes"]}
        assert after["connections"] == before["connections"]


@pytest.fixture
def layout_558_canvas(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path / "projects", snapshot_delay=0)
    monkeypatch.setattr(main, "FIREFLY_PROJECT_STORE", store)
    pid = store.create_project("synthetic 558 layout")["id"]
    tab = object()
    register_project_session(tab, pid)
    try:
        with TestClient(main.app, base_url="http://127.0.0.1:3558") as client:
            canvas = Layout558Canvas(store, client, pid)
            canvas.write({"id": "actor", "type": "smart-agent", "x": -1000, "y": 40},
                         {"id": "foreign", "type": "smart-agent", "x": -500, "y": 40})
            yield canvas
    finally:
        unregister_project_session(tab)
        store.close()


def test_layout_558_default_creation_then_group_create_and_undo(layout_558_canvas):
    c = layout_558_canvas
    a, b, untouched = c.create_cards("first", "second", "leave in chat")
    initial = c.nodes()
    chat_id = initial["actor"]["chatFrameId"]
    chat = initial[chat_id]
    assert chat["chatFrame"] is True
    assert chat["chatFrameFor"] == chat["agentNodeId"] == "actor"
    assert chat["createdBy"] == "agent"
    assert chat["items"] == [a, b, untouched]
    assert all(initial[i]["agentNodeId"] == "actor" for i in chat["items"])
    before = c.snapshot()
    args = {"node_ids": [a, b], "title": "new layout", "anchor": {"x": 1200, "y": 400}}
    reply = c.rest("group_create", args)
    assert reply.status_code == 200, reply.text
    result = reply.json()
    group_id = result["group_id"]
    after = c.nodes()
    assert after[chat_id] == {**chat, "items": [untouched]}
    assert after[untouched] == initial[untouched]
    assert after["actor"] == initial["actor"]
    assert after[group_id]["items"] == [a, b]
    assert result["moved"] == [a, b]
    assert result["skipped"] == []
    placed = c.snapshot()
    reused = c.rest("group_create", args).json()
    assert reused["reused"] is True and reused["group_id"] == group_id and "op_id" not in reused
    assert c.snapshot() == placed
    c.assert_undo("group_create", result, before, [a, b, chat_id, group_id])


def test_layout_558_default_creation_then_align_and_undo(layout_558_canvas):
    c = layout_558_canvas
    a, b = c.create_cards("first", "second")
    [anchor] = c.create_cards("unframed anchor", x=2000, y=1200)
    initial = c.nodes()
    chat_id = initial["actor"]["chatFrameId"]
    chat = initial[chat_id]
    assert chat["chatFrame"] is True and chat["chatFrameFor"] == "actor"
    assert chat["items"] == [a, b]
    assert all(initial[i]["agentNodeId"] == "actor" and initial[i]["y"] != 1200 for i in chat["items"])
    before = c.snapshot()
    args = {"node_ids": [anchor, a, b], "edge": "top"}
    reply = c.rest("align", args)
    assert reply.status_code == 200, reply.text
    result = reply.json()
    assert result["moved"] == [a, b], result
    assert result["skipped"] == []
    assert c.nodes() == {**initial, chat_id: {**chat, "items": []},
                         a: {**initial[a], "y": 1200}, b: {**initial[b], "y": 1200}}
    c.assert_already_in_position("align", args, c.snapshot())
    c.assert_undo("align", result, before, [a, b, chat_id])


@pytest.mark.parametrize("ref_frame", [False, True])
@pytest.mark.parametrize("tool", ["align", "group_arrange"])
def test_layout_558_ref_marked_layout_equals_plain_frame(layout_558_canvas, ref_frame, tool):
    c = layout_558_canvas
    a, b = c.create_cards("first", "second", x=400, y=600)
    nodes = c.nodes()
    c.write({**nodes[a], "x": 200, "y": 600}, {**nodes[b], "x": 700, "y": 450},
            {"id": "layout", "type": "smart-group", "items": [a, b], "layoutFrame": True,
             "refFrame": ref_frame, "x": 100, "y": 100, "w": 1200, "h": 1000, **ownership_fields("actor")})
    before = c.snapshot()
    if tool == "align":
        reply = c.rest(tool, {"node_ids": [a, b], "edge": "top"})
        assert reply.status_code == 200, reply.text
        assert reply.json()["moved"] == [b], reply.json()
        assert c.nodes()[b]["y"] == 600
        c.assert_undo(tool, reply.json(), before, [b])
        return
    reply = c.rest(tool, {"group_id": "layout", "layout": "column", "sort_by": "title"})
    assert reply.status_code == 200, reply.text
    assert reply.json()["moved"] == [a, b]
    after = c.nodes()
    assert (after[a]["x"], after[a]["y"]) == (120, 160)
    assert (after[b]["x"], after[b]["y"]) == (120, 416)
    assert after["layout"]["refFrame"] is ref_frame
    c.assert_undo("group_arrange", reply.json(), before, [a, b, "layout"])


def test_layout_558_chat_marker_still_excludes_frame_from_group_arrange(layout_558_canvas):
    c = layout_558_canvas
    [card] = c.create_cards("first")
    nodes = c.nodes()
    chat_id = nodes["actor"]["chatFrameId"]
    assert nodes[chat_id]["items"] == [card]
    c.write({**nodes[chat_id], "layoutFrame": True, "refFrame": True})
    before = c.snapshot()
    reply = c.rest("group_arrange", {"group_id": chat_id, "layout": "row"})
    assert reply.status_code == 400, reply.text
    assert reply.json()["detail"]["details"] == {"group_id": chat_id}
    assert c.snapshot() == before


def test_layout_558_distribute_moves_only_changed_members_and_restores_every_field(layout_558_canvas):
    c = layout_558_canvas
    a, b, untouched = c.create_cards("first", "second", "keep in chat")
    initial = c.nodes()
    chat_id = initial["actor"]["chatFrameId"]
    c.write({**initial[a], "x": 100, "y": 100}, {**initial[b], "x": 500, "y": 100})
    initial = c.nodes()
    before = c.snapshot()
    args = {"node_ids": [a, b], "axis": "x", "gap": 24}
    reply = c.rest("distribute", args)
    assert reply.status_code == 200, reply.text
    result = reply.json()
    assert result["moved"] == [b], result
    assert result["skipped"] == []
    assert c.nodes() == {**initial, b: {**initial[b], "x": 440},
                         chat_id: {**initial[chat_id], "items": [a, untouched]}}
    c.assert_already_in_position("distribute", args, c.snapshot())
    c.assert_undo("distribute", result, before, [b, chat_id])


@pytest.mark.parametrize("tool,params,status,code", [
    ("group_create", {"title": "forbidden"}, 403, "NOT_ALLOWED_ON_USER_NODE"),
    ("align", {"edge": "top"}, 400, "TOO_FEW_NODES"),
    ("distribute", {"axis": "x"}, 400, "TOO_FEW_NODES"),
])
def test_layout_558_foreign_user_and_shared_chat_members_stay_put(layout_558_canvas, tool, params, status, code):
    c = layout_558_canvas
    [own] = c.create_cards("shared")
    [foreign] = c.create_cards("foreign", actor="foreign")
    nodes = c.nodes()
    chat = nodes[nodes["actor"]["chatFrameId"]]
    c.write({**chat, "items": [own, "manual"]},
            {"id": "manual", "type": "smart-prompt", "x": 1000, "y": 900},
            {"id": "other-group", "type": "smart-group", "items": [own], "x": 0, "y": 0, "w": 800, "h": 400})
    before = c.snapshot()
    ops = c.client.get(f"{c.url}/ops").json()
    reply = c.rest(tool, {"node_ids": [foreign, "manual", own], "include_user_nodes": True, **params})
    assert reply.status_code == status, reply.text
    error = reply.json()["detail"]
    assert error["code"] == code
    assert error["details"]["skipped"] == [{"id": foreign, "reason": "OTHER_AGENT"},
                                           {"id": "manual", "reason": "USER_NODE"},
                                           {"id": own, "reason": "MULTIPLE_MEMBERSHIPS"}]
    assert all(phrase in error["hint"] for phrase in ("canvas.update_node", "手动处理", "修正多重归属"))
    assert c.snapshot() == before
    assert c.client.get(f"{c.url}/ops").json() == ops


@pytest.mark.parametrize("target,changes,reason,next_step", [
    ("frame", {"locked": True}, "LOCKED_CHAT_FRAME", "解锁会话框"),
    ("frame", {"w": 0}, "INVALID_MEMBERSHIP", "检查框的尺寸"),
    ("frame", {"items": ["missing-node"]}, "INVALID_MEMBERSHIP", "成员 ID"),
    ("frame", {"chatFrameFor": "foreign"}, "UNAUTHORIZED_CHAT_FRAME", "本 Agent 绑定"),
    ("frame", {"createdBy": "user", "agentNodeId": ""}, "UNAUTHORIZED_CHAT_FRAME", "本 Agent 绑定"),
    ("actor", {"chatFrameId": None}, "UNAUTHORIZED_CHAT_FRAME", "本 Agent 绑定"),
    ("card", {"userTouchedAt": 123}, "USER_TAKEN_OVER", "用户接管"),
    ("card", {"promptEditedByUser": True}, "USER_TAKEN_OVER", "用户接管"),
    ("card", {"locked": True}, "LOCKED_NODE", "解锁该卡片"),
])
def test_layout_558_invalid_or_protected_transfer_is_refused(layout_558_canvas, target, changes, reason, next_step):
    c = layout_558_canvas
    [card] = c.create_cards("first")
    [anchor] = c.create_cards("unframed anchor", x=2000, y=1200)
    nodes = c.nodes()
    chat_id = nodes["actor"]["chatFrameId"]
    identity = {"frame": chat_id, "actor": "actor", "card": card}[target]
    update = {**nodes[identity], **changes}
    if "items" in changes:
        update["items"] = [card, *changes["items"]]
    c.write(update)
    before = c.snapshot()
    reply = c.rest("align", {"node_ids": [anchor, card], "edge": "top", "include_user_nodes": True})
    assert reply.status_code == 400, reply.text
    error = reply.json()["detail"]
    assert error["code"] == "TOO_FEW_NODES"
    assert error["details"]["skipped"] == [{"id": anchor, "reason": "TOO_FEW_ELIGIBLE_NODES"},
                                           {"id": card, "reason": reason}]
    assert next_step in error["hint"]
    assert c.snapshot() == before


def test_layout_558_existing_layout_frame_bounds_abort_the_batch(layout_558_canvas):
    c = layout_558_canvas
    [draft] = c.create_cards("draft in chat")
    [anchor] = c.create_cards("free", x=0, y=1000)
    [card] = c.create_cards("bounded", x=220, y=260)
    c.write({"id": "layout", "type": "smart-group", "items": [card], "layoutFrame": True,
             "x": 100, "y": 100, "w": 800, "h": 500, **ownership_fields("actor")})
    before = c.snapshot()
    reply = c.rest("align", {"node_ids": [anchor, draft, card], "edge": "top"})
    assert reply.status_code == 400, reply.text
    error = reply.json()["detail"]
    assert error["code"] == "INVALID_ARGUMENT"
    assert error["details"] == {"group_id": "layout", "skipped": [
        {"id": anchor, "reason": "ALREADY_IN_POSITION"},
        {"id": draft, "reason": "BATCH_BLOCKED_BY_BOUNDS"}, {"id": card, "reason": "OUTSIDE_FRAME_BOUNDS"},
    ]}
    assert "canvas.group_arrange" in error["hint"]
    assert c.snapshot() == before


def test_layout_558_already_aligned_chat_cards_do_not_detach(layout_558_canvas):
    c = layout_558_canvas
    a, b = c.create_cards("first", "second")
    nodes = c.nodes()
    c.write({**nodes[b], "y": nodes[a]["y"]})
    c.assert_already_in_position("align", {"node_ids": [a, b], "edge": "top"}, c.snapshot())
