"""Membership planning and the exact persisted/inverted canvas fields (#569)."""
from copy import deepcopy
from io import BytesIO

import pytest
from fastapi import HTTPException
from PIL import Image

from app.services import agent_layout, agent_ops_delta
from app.services.agent_node_state import ownership_fields
from firefly_projects import ProjectStore, RevisionConflict


OWNER = ownership_fields("actor")
FOREIGN = ownership_fields("foreign")


def card(identity, *, x=70, y=81, owner=OWNER, **fields):
    return {"id": identity, "type": "smart-image", "x": x, "y": y, "w": 124, "h": 179,
            "title": identity, "scale": 2, "custom": {"keep": True}, **owner, **fields}


def group(identity="target", *, items=(), owner=OWNER, **fields):
    return {"id": identity, "type": "smart-group", "x": 15, "y": 27, "w": 640, "h": 490,
            "title": identity, **owner, **{"layoutFrame": True, **fields}, "items": list(items)}


def membership_canvas(*nodes, connections=()):
    return {"nodes": [{"id": "actor", "type": "smart-agent", "chatFrameId": "chat"}, *nodes],
            "connections": list(connections)}


def make(snapshot, operation, ids=None, **args):
    params = {"group_id": "target", **args}
    if ids is not None:
        params["node_ids"] = ids
    return agent_layout.make_plan(snapshot, f"canvas.{operation}", params, "actor", None, 569)


def refused(snapshot, operation, ids=None, **args):
    before = deepcopy(snapshot)
    with pytest.raises(HTTPException) as error:
        make(snapshot, operation, ids, **args)
    assert snapshot == before
    return error.value


def membership_nodes_by_id(snapshot):
    return {node["id"]: node for node in snapshot["nodes"]}


@pytest.fixture
def membership_project(tmp_path):
    store = ProjectStore(tmp_path / "projects", snapshot_delay=0)
    try:
        pid = store.create_project("synthetic #569 membership")['id']
        png = BytesIO()
        Image.new("RGB", (5, 3), (12, 34, 56)).save(png, "PNG")
        media = store.import_media(pid, png.getvalue(), "test.png", "image/png")
        yield store, pid, media["asset_id"]
    finally:
        store.close()


@pytest.mark.parametrize("operation", ["group_add", "group_remove", "ungroup"])
def test_membership_roundtrip_preserves_exact_fields_media_edges_and_inverse(membership_project, operation):
    store, pid, asset = membership_project
    image = card("image", images=[{"asset_id": asset, "width": 5, "height": 3}],
                 naturalWidth=5, naturalHeight=3)
    peer = card("peer", x=220, y=81, inputNodeIds=["image"])
    target = group(items=[] if operation == "group_add" else ["image"], refFrame=True,
                   planSection="section", images=[], collapsible=False)
    edge = {"id": "wire", "from": "image", "to": "peer", "toPort": "seed"}
    initial = membership_canvas(image, peer, target, connections=[edge])
    store.apply_mutations(pid, [{"op": "upsert_node", "node": node} for node in initial["nodes"]]
                          + [{"op": "upsert_edge", "edge": edge}], base_revision=store.canvas(pid)["revision"])
    before = store.canvas(pid)
    expected = membership_nodes_by_id(before)
    plan = make(before, operation, None if operation == "ungroup" else ["image"])
    assert plan.confirm == []
    assert plan.affected_node_ids == ["target", "image"]
    result_ids = "added" if operation == "group_add" else "removed"
    assert plan.result == {"group_id": "target", result_ids: ["image"], "skipped": [], "moved": []}
    if operation == "ungroup":
        assert plan.mutations == [{"op": "remove_node", "node_id": "target"}]
        del expected["target"]
    else:
        changed = {**expected["target"], "items": ["image"] if operation == "group_add" else []}
        assert plan.mutations == [{"op": "upsert_node", "node": changed}]
        expected["target"] = changed
    store.apply_mutations(pid, plan.mutations, base_revision=before["revision"])
    after = store.canvas(pid)
    assert membership_nodes_by_id(after) == expected
    assert after["connections"] == before["connections"] == [edge]
    assert store.media_record(pid, asset)["asset_id"] == asset
    delta = agent_ops_delta.build_delta(before, after)
    assert [(entry["id"], entry["path"]) for entry in delta] == [
        ("target", [] if operation == "ungroup" else ["items"]),
    ]
    restored, conflicts, already = agent_ops_delta.apply_inverse(after, delta)
    assert not conflicts and not already
    assert agent_ops_delta.build_delta(before, restored) == []


def test_stale_ungroup_plan_cannot_remove_frame_after_a_member_edit(membership_project):
    store, pid, _ = membership_project
    initial = membership_canvas(card("member"), group(items=["member"]))
    store.apply_mutations(pid, [{"op": "upsert_node", "node": node} for node in initial["nodes"]],
                          base_revision=store.canvas(pid)["revision"])
    preview = store.canvas(pid)
    plan = make(preview, "ungroup")
    edited = {**membership_nodes_by_id(preview)["member"], "userTouchedAt": 570}
    store.apply_mutations(pid, [{"op": "upsert_node", "node": edited}], base_revision=preview["revision"])
    live = store.canvas(pid)
    with pytest.raises(RevisionConflict):
        store.apply_mutations(pid, plan.mutations, base_revision=preview["revision"])
    assert store.canvas(pid) == live


def test_add_undo_restores_chat_items_new_member_coordinates_and_frame_bounds(membership_project):
    store, pid, asset = membership_project
    anchored = card("anchored", x=65, y=230, locked=True)
    joining = card("joining", x=5000, y=5000, images=[{"asset_id": asset}], inputNodeIds=["anchored"])
    chat = group("chat", items=["joining"], chatFrame=True, chatFrameFor="actor", layoutFrame=False)
    target = group(items=["anchored"], h=400)
    initial = membership_canvas(anchored, joining, chat, target)
    store.apply_mutations(pid, [{"op": "upsert_node", "node": node} for node in initial["nodes"]],
                          base_revision=store.canvas(pid)["revision"])
    before = store.canvas(pid)
    plan = make(before, "group_add", ["joining"])
    assert plan.result["moved"] == ["joining"]
    assert plan.affected_node_ids == ["target", "joining", "chat"]
    store.apply_mutations(pid, plan.mutations, base_revision=before["revision"])
    after = store.canvas(pid)
    persisted = membership_nodes_by_id(after)
    assert persisted["anchored"] == anchored
    assert persisted["chat"] == {**chat, "items": []}
    moved = persisted["joining"]
    assert moved == {**joining, "x": moved["x"], "y": moved["y"]}
    assert moved["y"] >= anchored["y"] + anchored["h"]
    frame = persisted["target"]
    assert frame == {**target, "items": ["anchored", "joining"], "h": frame["h"]}
    assert frame["y"] + frame["h"] > moved["y"] + moved["h"]
    delta = agent_ops_delta.build_delta(before, after)
    assert {(entry["id"], tuple(entry["path"])) for entry in delta} == {
        ("target", ("items",)), ("target", ("h",)), ("chat", ("items",)),
        ("joining", ("x",)), ("joining", ("y",)),
    }
    restored, conflicts, already = agent_ops_delta.apply_inverse(after, delta)
    assert not conflicts and not already
    assert agent_ops_delta.build_delta(before, restored) == []


def test_add_transfers_only_admitted_members_from_bound_chat_and_never_absorbs_cards():
    chat_card = card("chat-card", x=220, y=81, pending=1, inputNodeIds=["stay"])
    stay = card("stay", x=380, y=81)
    target = group(items=["member"], refFrame=True)
    chat = group("chat", items=["chat-card", "stay", "chat-user", "chat-taken", "chat-locked"],
                 chatFrame=True, chatFrameFor="actor", layoutFrame=False)
    snapshot = membership_canvas(chat_card, stay, target, chat, card("member"), card("free", x=380, y=81),
                      card("chat-user", owner={}), card("chat-taken", userTouchedAt=2), card("chat-locked", locked=True),
                      card("other-frame-member"), group("other-frame", items=["other-frame-member"]),
                      card("foreign", owner=FOREIGN), card("multi"), group("a", items=["multi"]),
                      group("b", items=["multi"]), card("legacy", smartGroupMember=True), group("nested"))
    before = deepcopy(snapshot)
    plan = make(snapshot, "group_add", ["chat-card", "member", "other-frame-member", "chat-user", "chat-taken",
                                        "chat-locked", "foreign", "multi", "legacy", "nested", "missing", "free"],
                include_user_nodes=True)
    assert snapshot == before
    assert plan.confirm == []
    assert plan.affected_node_ids == ["target", "chat-card", "free", "chat"]
    assert plan.result == {
        "group_id": "target", "added": ["chat-card", "free"], "moved": [],
        "skipped": [{"id": identity, "reason": reason} for identity, reason in [
            ("member", "ALREADY_IN_GROUP"), ("other-frame-member", "ALREADY_GROUPED"),
            ("chat-user", "USER_NODE"), ("chat-taken", "USER_TAKEN_OVER"), ("chat-locked", "LOCKED_NODE"),
            ("foreign", "OTHER_AGENT"), ("multi", "MULTIPLE_MEMBERSHIPS"), ("legacy", "LEGACY_MEMBERSHIP"),
            ("nested", "NESTED_GROUP"), ("missing", "NODE_NOT_FOUND"),
        ]],
    }
    assert {m["node"]["id"]: m for m in plan.mutations} == {
        node["id"]: {"op": "upsert_node", "node": {**node, "items": ids}}
        for node, ids in [(chat, ["stay", "chat-user", "chat-taken", "chat-locked"]),
                          (target, ["member", "chat-card", "free"])]
    }


@pytest.mark.parametrize(("chat_id", "fields", "reason"), [
    ("unbound", {}, "UNAUTHORIZED_CHAT_FRAME"),
    ("chat", {"chatFrameFor": "foreign"}, "UNAUTHORIZED_CHAT_FRAME"),
    ("chat", {"userTouchedAt": 2}, "UNAUTHORIZED_CHAT_FRAME"),
    ("chat", {"locked": True}, "LOCKED_CHAT_FRAME"),
    ("chat", {"items": ["c", "c"]}, "INVALID_MEMBERSHIP"),
])
def test_add_does_not_broaden_existing_chat_transfer(chat_id, fields, reason):
    frame = {**group(chat_id, items=["c"], chatFrame=True, layoutFrame=False), **fields}
    error = refused(membership_canvas(group(), card("c"), frame), "group_add", ["c"], include_user_nodes=True)
    assert error.detail["details"] == {"group_id": "target", "skipped": [{"id": "c", "reason": reason}]}


@pytest.mark.parametrize("operation", ["group_add", "group_remove", "ungroup"])
@pytest.mark.parametrize(("fields", "reason"), [
    ({"layoutFrame": False}, "LEGACY_GROUP"),
    ({"layoutFrame": False, "refFrame": True}, "REFERENCE_FRAME"),
    ({"chatFrame": True, "refFrame": True}, "CHAT_FRAME"),
    ({"owner": FOREIGN}, "OTHER_AGENT"),
    ({"locked": True}, "LOCKED_NODE"),
    ({"w": 0}, "INVALID_MEMBERSHIP"),
])
def test_frame_admission_protects_shape_and_owner(operation, fields, reason):
    error = refused(membership_canvas(group(**fields), card("c")), operation, None if operation == "ungroup" else ["c"],
                    include_user_nodes=True)
    assert error.detail["details"]["group_id"] == "target"
    assert error.detail["details"]["skipped"] == [{"id": "target", "reason": reason}]


@pytest.mark.parametrize("operation", ["group_remove", "ungroup"])
def test_invalid_target_membership_cannot_be_silently_removed(operation):
    snapshot = membership_canvas(group(items=["shared"]), card("shared"), group("other", items=["shared"]))
    error = refused(snapshot, operation, None if operation == "ungroup" else ["shared"])
    assert error.detail["details"]["skipped"] == [{"id": "shared", "reason": "MULTIPLE_MEMBERSHIPS"}]
    assert error.detail["details"]["group_id"] == "target"


def test_no_eligible_or_noop_does_not_succeed_and_empty_frame_can_be_ungrouped():
    snapshot = membership_canvas(group(items=["c"]), card("c"), card("outside"))
    for operation, node_id, reason in [("group_add", "c", "ALREADY_IN_GROUP"),
                                        ("group_remove", "outside", "NOT_IN_GROUP")]:
        error = refused(snapshot, operation, [node_id])
        assert (error.status_code, error.detail["code"]) == (400, "INVALID_ARGUMENT")
        assert error.detail["details"]["skipped"] == [{"id": node_id, "reason": reason}]
    assert make(membership_canvas(group()), "ungroup").mutations == [{"op": "remove_node", "node_id": "target"}]


def test_remove_changes_only_items_skipping_locked_foreign_and_unconfirmed_user():
    target = group(items=["keep", "locked", "owned", "foreign", "user"])
    snapshot = membership_canvas(target, card("keep"), card("locked", locked=True), card("owned"),
                      card("foreign", owner=FOREIGN), card("user", owner={}))
    plan = make(snapshot, "group_remove", ["locked", "foreign", "user", "owned"])
    assert plan.result["removed"] == ["owned"]
    assert plan.result["skipped"] == [{"id": identity, "reason": reason} for identity, reason in [
        ("locked", "LOCKED_NODE"), ("foreign", "OTHER_AGENT"), ("user", "USER_NODE"),
    ]]
    assert plan.confirm == []
    assert plan.mutations == [{"op": "upsert_node", "node": {**target, "items": ["keep", "locked", "foreign", "user"]}}]


@pytest.mark.parametrize("operation", ["group_add", "group_remove", "ungroup"])
def test_user_frame_and_listed_user_members_use_existing_confirmation_shape(operation):
    target = group(owner={}, items=[] if operation == "group_add" else ["user", "own"])
    user = card("user", owner={})
    snapshot = membership_canvas(target, user, card("own"))
    ids = None if operation == "ungroup" else ["user", "own"]
    extra = {"named_member_ids": ["user"]} if operation == "ungroup" else {}
    assert refused(snapshot, operation, ids).detail["details"]["skipped"] == [{"id": "target", "reason": "USER_NODE"}]
    plan = make(snapshot, operation, ids, include_user_nodes=True, **extra)
    assert plan.confirm == [{"id": n["id"], "title": n["title"],
                             "before": {"x": n["x"], "y": n["y"]}, "after": {"x": n["x"], "y": n["y"]}}
                            for n in [target, user]]


def test_ungroup_allowlist_is_opt_in_and_must_match_current_members():
    snapshot = membership_canvas(group(items=["c"]), card("c"), card("outside", owner={}))
    error = refused(snapshot, "ungroup", ["c"], include_user_nodes=True)
    assert "named_member_ids" in error.detail["message"]
    error = refused(snapshot, "ungroup", named_member_ids=["c"])
    assert error.detail["message"] == "named_member_ids requires include_user_nodes: true"
    error = refused(snapshot, "ungroup", named_member_ids=["outside"], include_user_nodes=True)
    assert error.detail["details"] == {"group_id": "target", "named_member_ids": ["outside"]}


def test_ungroup_is_all_or_nothing_even_when_some_members_are_named():
    snapshot = membership_canvas(group(items=["own", "foreign", "named", "unnamed", "locked"]), card("own"),
                      card("foreign", owner=FOREIGN), card("named", owner={}), card("unnamed", owner={}),
                      card("locked", locked=True))
    error = refused(snapshot, "ungroup", include_user_nodes=True, named_member_ids=["named", "locked", "foreign"])
    assert (error.status_code, error.detail["code"]) == (403, "NOT_ALLOWED_ON_USER_NODE")
    assert error.detail["details"]["skipped"] == [{"id": identity, "reason": reason} for identity, reason in [
        ("foreign", "OTHER_AGENT"), ("unnamed", "USER_NODE"), ("locked", "LOCKED_NODE"),
    ]]


@pytest.mark.parametrize(("target_fields", "connections", "reason"), [
    ({"images": [{"asset_id": "image"}]}, [], "FRAME_OWNS_MEDIA"),
    ({"images": [{"legacy": True}]}, [], "FRAME_OWNS_MEDIA"),
    ({"inputAssetId": "asset"}, [], "FRAME_OWNS_MEDIA"),
    ({}, [{"id": "wire", "sourceNodeId": "target", "targetNodeId": "c"}], "FRAME_HAS_CONNECTIONS"),
])
def test_ungroup_refuses_removal_that_would_lose_media_or_edges(target_fields, connections, reason):
    error = refused(membership_canvas(group(items=["c"], **target_fields), card("c"), connections=connections), "ungroup")
    assert error.detail["details"]["skipped"] == [{"id": "target", "reason": reason}]


@pytest.mark.parametrize("reference", [{"inputNodeIds": ["target"]}, {"historyFor": "target"}, {"chatFrameId": "target"}])
def test_ungroup_refuses_to_leave_dangling_node_references(reference):
    error = refused(membership_canvas(group(), card("peer", **reference)), "ungroup")
    assert error.detail["details"]["skipped"] == [{"id": "target", "reason": "FRAME_IS_REFERENCED"}]
