"""Pure #567 node-read contract; all project and media data is synthetic."""
from __future__ import annotations

import copy
import json

import pytest
from fastapi import HTTPException

from app.services.agent_node_state import project_nodes


def node_567(node_id, kind="smart-image", **values):
    return {"id": node_id, "type": kind, **values}


def canvas_567(*nodes, **values):
    return {"project_id": "project-a", "revision": 7, "nodes": list(nodes), **values}


def node_ids_567(result):
    return [row["id"] for row in result["nodes"]]


def test_legacy_projection_preserves_b2b7598_json_and_group_shape():
    fixture = canvas_567(
        node_567("g", "smart-group", title="Frame", items=["n", "missing", "n"], layoutFrame=True),
        node_567("n", "smart-prompt", text="Saved text", generationState="ready", x=4),
        connections=[{"from": "src", "to": "n"}],
    )
    # Keep the pre-pagination key order, including the #558 addition after the legacy group fields.
    expected = (
        b'{"nodes":[{"id":"n","type":"smart-prompt","title":"Saved text","x":4,"y":0,"w":null,"h":null,'
        b'"group_id":"g","createdBy":"user","agentNodeId":null,"userTouchedAt":null,"promptEditedByUser":false,'
        b'"agentStatus":null,"lastFailure":null,"incoming":["src"],"outgoing":[],"status":"ready",'
        b'"prompt_preview":"Saved text"}],"count":1,"groups":[{"id":"g","type":"smart-group","title":"Frame",'
        b'"x":0,"y":0,"w":null,"h":null,"items":["n"],"createdBy":"user","agentNodeId":null,"refFrame":false,'
        b'"chatFrame":false,"layoutFrame":true,"image_count":0}]}'
    )
    kwargs = {"group_id": "g", "created_by": "user", "fields": ["prompt"]}
    old = project_nodes(fixture, **kwargs)
    assert json.dumps(old, separators=(",", ":")).encode() == expected
    assert project_nodes(fixture, **kwargs, read_options={}) == old
    filtered = project_nodes(fixture, **kwargs, read_options={"query": "missing", "limit": 1})
    assert filtered == {"nodes": [], "count": 0, "groups": old["groups"], "total_matched": 0, "next_cursor": None}


def test_query_matches_raw_title_prompt_body_and_loop_fields_literal_casefold():
    prefix = "x" * 160
    fixture = canvas_567(
        node_567("title", title="Straße [A]+"),
        node_567("prompt", promptDraftText="short", prompt=prefix + " STRASSE [A]+ end"),
        node_567("run", runPrompt="strasse [a]+"),
        node_567("text", "smart-prompt", text=prefix + " Straße [A]+"),
        node_567("body", body=prefix + " Straße [A]+"),
        node_567("loop", "smart-loop", variablePrompts=[None, prefix + " Straße [A]+"]),
        node_567("loop-old", "smart-loop", variablePrompt=prefix + " Straße [A]+"),
        node_567("chat-body", "smart-conversation", messages=[{"text": prefix + " Straße [A]+"}]),
        node_567("regex-decoy", title="Straße AAA"),
        node_567("split-decoy", title="Straße ", prompt="[A]+"),
        node_567("stringified-decoy", text={"content": "Straße [A]+"}),
    )
    result = project_nodes(fixture, fields=[], read_options={"query": "STRASSE [a]+"})
    assert node_ids_567(result) == ["title", "prompt", "run", "text", "body", "loop", "loop-old", "chat-body"]
    assert result["total_matched"] == result["count"] == 8 and result["next_cursor"] is None
    assert all("prompt_preview" not in row for row in result["nodes"])


def test_query_length_is_measured_before_unicode_casefold():
    query = "ß" * 200
    fixture = canvas_567(node_567("match", title="SS" * 200))
    assert node_ids_567(project_nodes(fixture, read_options={"query": query})) == ["match"]
    with pytest.raises(HTTPException) as caught:
        project_nodes(fixture, read_options={"query": query + "ß"})
    assert (caught.value.status_code, caught.value.detail["code"]) == (400, "INVALID_ARGUMENT")


def test_type_matches_canonical_storage_types_and_ui_legacy_aliases():
    fixture = canvas_567(
        node_567("image"), node_567("legacy", "smart-container"), node_567("old-image", "image"), {"id": "untyped"},
        node_567("legacy-agent", "agent"), node_567("legacy-chat", "conversation"), node_567("prompt", "smart-prompt"),
    )
    selected = project_nodes(fixture, read_options={"type": "smart-image"})
    assert node_ids_567(selected) == ["image", "legacy", "old-image", "untyped"]
    assert selected["nodes"] == project_nodes(fixture)["nodes"][:4]
    assert node_ids_567(project_nodes(fixture, read_options={"type": "smart-agent"})) == ["legacy-agent"]
    assert node_ids_567(project_nodes(fixture, read_options={"type": "smart-conversation"})) == ["legacy-chat"]


def test_status_maps_persisted_ui_state_without_counting_input_previews_or_old_failures():
    result_image = {"asset_id": "synthetic-asset"}
    fixture = canvas_567(
        node_567("blank"), node_567("preview", images=[{"url": "preview.png", "loopInputPreview": True}]),
        node_567("planned", "agent-task", status="planned"), node_567("uncertain", "agent-task", status="uncertain"),
        node_567("deleted", generationState="ready", resultDeleted=True), node_567("later-cancelled"),
        node_567("queued-task", "agent-task", status="queued"), node_567("active", pending=1, images=[result_image]),
        node_567("submission", generationSubmissions=[{"idempotencyKey": "in-progress"}]),
        node_567("active-agent", "smart-agent", agentStatus="generating"),
        node_567("old-failed", failedGenerationTasks=[{"taskId": "old"}], images=[result_image]),
        node_567("task-result", "agent-task", status="succeeded"),
        node_567("generated-text", "smart-prompt", text="result", generationState="succeeded"),
        node_567("legacy-result", "smart-container", inputImage={"url": "old.png"}),
        node_567("failed-image", failedGenerationTasks=[{"taskId": "fail"}]),
        node_567("failed-agent", "smart-agent", agentStatus="failed"),
        node_567("failed-prompt", "smart-prompt", generationState="failed"), node_567("history-failed"),
        node_567("retrieval-failed", pending=1, pendingTasks=[{"taskId": "retrieve", "download": {"status": "download_failed"}}]),
        node_567("recoverable", recoveredGenerationTasks=[{"taskId": "old", "recoverTaskId": "recover", "failed": True}]),
        history=[
            {"result_node_id": "deleted", "status": "failed"},
            {"result_node_id": "history-failed", "status": "timeout"},
            {"result_node_id": "later-cancelled", "status": "cancelled", "completed_at": 3},
            {"result_node_id": "later-cancelled", "status": "failed", "completed_at": 2},
            {"source_node_id": "blank", "status": "failed"},
        ],
    )
    for status, expected in {
        "empty": ["blank", "preview", "planned", "uncertain", "deleted", "later-cancelled"],
        "running": ["queued-task", "active", "submission", "active-agent"],
        "result": ["old-failed", "task-result", "generated-text", "legacy-result"],
        "failed": ["failed-image", "failed-agent", "failed-prompt", "history-failed", "retrieval-failed", "recoverable"],
    }.items():
        assert node_ids_567(project_nodes(fixture, read_options={"status": status})) == expected


def test_starred_uses_any_stored_image_mark_only_and_combines_filters():
    fixture = canvas_567(
        node_567("group", "smart-group", items=["marked", "cached", "other-owner"]),
        node_567("marked", title="Find me", createdBy="agent", agentNodeId="maker",
             images=[None, {"asset_id": "first"}, {"asset_id": "second", "marked": True}]),
        node_567("cached", title="Find me", createdBy="agent", agentNodeId="maker",
             images=[{"asset_id": "cached", "marked": False}], curated=["cached"]),
        node_567("other-owner", title="Find me", images=[{"marked": True}]),
        node_567("other-group", title="Find me", createdBy="agent", agentNodeId="maker", images=[{"marked": True}]),
        markedAssetIds=["cached"],
    )
    before = copy.deepcopy(fixture)
    options = {"query": "find", "type": "smart-image", "status": "result", "starred": True, "limit": 1}
    hit = project_nodes(fixture, group_id="group", created_by="agent", read_options=options)
    miss = project_nodes(fixture, group_id="group", created_by="agent", read_options={**options, "starred": False})
    assert node_ids_567(hit) == ["marked"] and node_ids_567(miss) == ["cached"]
    assert hit["total_matched"] == miss["total_matched"] == 1
    assert hit["next_cursor"] is None and fixture == before


@pytest.mark.parametrize("page_size", [1, 29, 100, 200])
def test_200_nodes_in_storage_order_without_repeats_or_omissions(page_size):
    fixture = canvas_567(*(node_567(f"n-{i:03}") for i in range(199, -1, -1)))
    legacy = project_nodes(fixture)
    options = {"limit": page_size}
    combined = []
    while True:
        result = project_nodes(fixture, read_options=options)
        assert 1 <= result["count"] == len(result["nodes"]) <= page_size
        assert result["total_matched"] == 200 and result["groups"] == legacy["groups"]
        combined += result["nodes"]
        assert len(combined) <= 200
        if result["next_cursor"] is None:
            break
        options["cursor"] = result["next_cursor"]
    assert combined == legacy["nodes"]
    assert len({row["id"] for row in combined}) == 200


def test_cursor_is_bound_to_filters_projection_page_size_and_project():
    fixture = canvas_567(
        node_567("g", "smart-group", items=["one", "two"]),
        node_567("one", title="MATCH", images=[{"url": "one.png"}]),
        node_567("two", title="match", images=[{"url": "two.png"}]),
    )
    filters = {"query": "match", "type": "smart-image", "status": "result", "starred": False, "limit": 1}
    kwargs = {"group_id": "g", "created_by": "user", "fields": ["prompt"], "project_id": "project-a"}
    first = project_nodes(fixture, **kwargs, read_options=filters)
    options = {**filters, "cursor": first["next_cursor"]}
    second = project_nodes(fixture, **kwargs, read_options={**options, "query": "MATCH"})
    assert node_ids_567(first) == ["one"] and node_ids_567(second) == ["two"] and second["next_cursor"] is None
    for key, value in {"query": "other", "type": "smart-agent", "status": "empty", "starred": True, "limit": 2}.items():
        with pytest.raises(HTTPException) as caught:
            project_nodes(fixture, **kwargs, read_options={**options, key: value})
        assert (caught.value.status_code, caught.value.detail["code"]) == (400, "INVALID_ARGUMENT")
    for key, value in {"group_id": None, "created_by": "agent", "fields": [], "project_id": "project-b"}.items():
        with pytest.raises(HTTPException) as caught:
            project_nodes(fixture, **{**kwargs, key: value}, read_options=options)
        assert (caught.value.status_code, caught.value.detail["code"]) == (400, "INVALID_ARGUMENT")


def test_valid_cursor_stale_after_mutation_instructs_restart_even_if_group_disappears():
    fixture = canvas_567(node_567("g", "smart-group", items=["one", "two"]), node_567("one"), node_567("two"))
    cursor = project_nodes(fixture, group_id="g", read_options={"limit": 1})["next_cursor"]
    mutated = {**fixture, "revision": 8, "nodes": [node_567("three")]}
    with pytest.raises(HTTPException) as caught:
        project_nodes(mutated, group_id="g", read_options={"limit": 1, "cursor": cursor})
    assert (caught.value.status_code, caught.value.detail["code"]) == (409, "CURSOR_STALE")
    assert "without" in caught.value.detail["hint"] and "cursor" in caught.value.detail["hint"]


@pytest.mark.parametrize("cursor", [None, True, 12, [], {}, "", "ﬀ", "a", "%%%", pytest.param("A" * 5000, id="oversized")])
def test_arbitrary_invalid_cursor_is_a_structured_error(cursor):
    with pytest.raises(HTTPException) as caught:
        project_nodes(canvas_567(node_567("one")), read_options={"limit": 1, "cursor": cursor})
    assert (caught.value.status_code, caught.value.detail["code"]) == (400, "INVALID_ARGUMENT")


def test_tampered_cursor_cannot_skip_nodes():
    fixture = canvas_567(node_567("one"), node_567("two"))
    cursor = project_nodes(fixture, read_options={"limit": 1})["next_cursor"]
    corrupted = ("A" if cursor[0] != "A" else "B") + cursor[1:]
    for invalid in (corrupted, cursor + "=", cursor + "\n"):
        with pytest.raises(HTTPException) as caught:
            project_nodes(fixture, read_options={"limit": 1, "cursor": invalid})
        assert (caught.value.status_code, caught.value.detail["code"]) == (400, "INVALID_ARGUMENT")


@pytest.mark.parametrize("options", [
    [], {"query": False}, {"query": None}, {"type": []}, {"type": "image"}, {"status": "complete"},
    {"starred": 0}, {"starred": "false"}, {"limit": True}, {"limit": 0}, {"limit": 201}, {"limit": 1.0},
    {"other": "unsupported"},
])
def test_invalid_filter_parameters_fail_in_the_domain(options):
    with pytest.raises(HTTPException) as caught:
        project_nodes(canvas_567(), read_options=options)
    assert (caught.value.status_code, caught.value.detail["code"]) == (400, "INVALID_ARGUMENT")
