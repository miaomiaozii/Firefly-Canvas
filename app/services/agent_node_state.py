"""Pure ownership defaults and canvas.list_nodes v2 projections.

This module reads an already-open canvas; it never repairs legacy data, writes a
store, resolves media, or invokes generation/routing. ``run`` is saved config,
not the actual execution request. ``refs`` prefers live Agent input edges.
"""
from __future__ import annotations

import math
import re
from collections import defaultdict
from collections.abc import Collection, Iterator
from typing import Any

from app.constants import (
    NODE_TYPE_AGENT, NODE_TYPE_CONVERSATION, NODE_TYPE_GROUP, NODE_TYPE_IMAGE,
    NODE_TYPE_LOCAL_EDIT, NODE_TYPE_LOOP, NODE_TYPE_PROMPT, NODE_TYPE_TASK,
)
from app.services.agent_errors import agent_error
from app.services.agent_read_cursor import encode_read_cursor, read_cursor_offset
from app.services.agent_refs import ROLES, managed_edge, managed_order, numbered_refs


_FIELDS = frozenset({"summary", "prompt", "refs", "run"})
_READ_SCOPE = "canvas.list_nodes"
_RESTART_READ = "Call canvas.list_nodes without cursor to start over."
_READ_TYPES = frozenset({
    NODE_TYPE_AGENT, NODE_TYPE_CONVERSATION, NODE_TYPE_GROUP, NODE_TYPE_IMAGE,
    NODE_TYPE_LOCAL_EDIT, NODE_TYPE_LOOP, NODE_TYPE_PROMPT, NODE_TYPE_TASK,
})
_READ_STATUSES = frozenset({"empty", "running", "failed", "result"})
_READ_KEYS = frozenset({"query", "type", "status", "starred", "limit", "cursor"})
_LEGACY_READ_TYPES = {
    "": NODE_TYPE_IMAGE, "image": NODE_TYPE_IMAGE, "smart-container": NODE_TYPE_IMAGE,
    "agent": NODE_TYPE_AGENT, "conversation": NODE_TYPE_CONVERSATION,
}
_FAILURE_STATES = frozenset({"failed", "timeout", "download_failed"})
# Same project-media ID syntax as ProjectStore._invalid_project_media_value.
_ASSET_ID = re.compile(r"[A-Za-z0-9._-]{1,200}")
_RATIO = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*:\s*([0-9]+(?:\.[0-9]+)?)")
# Saved browser presets: static/js/canvas-generation-tasks.js aspectRatioForRun.
_RATIO_PRESETS = {
    "square": "1:1", "portrait": "2:3", "landscape": "3:2",
    "portrait43": "3:4", "landscape43": "4:3", "story": "9:16",
    "wide": "16:9", "ultrawide": "21:9", "ultratall": "9:21",
    "portrait45": "4:5", "landscape45": "5:4", "portrait14": "1:4",
    "landscape14": "4:1", "portrait18": "1:8", "landscape18": "8:1",
}


def _nonempty_string(value: Any) -> str | None:
    # Identifiers are opaque: check for blank values without changing identity.
    return value if isinstance(value, str) and value.strip() else None


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _list(value: Any) -> list:
    return value if isinstance(value, list) else []


def _finite_number(value: Any) -> int | float | None:
    # bool is an int in Python, but not a stored coordinate/timestamp/count.
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return value
    return None


def ownership_fields(agent_node_id: str = "") -> dict:
    """Return fresh creation metadata from explicit caller context only.

    An empty context denotes ordinary user creation. Non-string or whitespace-
    only contexts are invalid, rather than silently creating an Agent owner.
    """
    if not isinstance(agent_node_id, str) or (agent_node_id and not agent_node_id.strip()):
        raise agent_error(
            400, "INVALID_ARGUMENT", "agent_node_id must be a nonblank string or omitted.",
            "Pass the initiating Agent node ID, or omit it for user creation.",
        )
    return {
        "createdBy": "agent" if agent_node_id else "user",
        "agentNodeId": agent_node_id or None,
        "userTouchedAt": None,
        "promptEditedByUser": False,
    }


def _ownership(node: dict) -> dict:
    agent_id = _nonempty_string(node.get("agentNodeId"))
    is_agent = node.get("createdBy") == "agent" and agent_id is not None
    touched = _finite_number(node.get("userTouchedAt"))
    return {
        "createdBy": "agent" if is_agent else "user",
        "agentNodeId": agent_id if is_agent else None,
        # Legal protection values survive even when creation metadata is corrupt.
        "userTouchedAt": touched if touched is not None and touched >= 0 else None,
        "promptEditedByUser": node.get("promptEditedByUser") is True,
    }


def _validate_fields(fields: Any) -> set[str]:
    # None is the internal omitted sentinel. Transport adapters must reject an
    # explicitly supplied JSON/query null before calling this pure helper.
    if fields is None:
        return set(_FIELDS)
    if not isinstance(fields, list) or any(
        not isinstance(field, str) or field not in _FIELDS for field in fields
    ):
        raise agent_error(
            400, "INVALID_ARGUMENT", "fields must be an array of summary, prompt, refs, or run.",
            "Omit fields for all blocks, or pass [] for summary only.",
        )
    return set(fields) | {"summary"}


def _last_failure(value: Any) -> dict | None:
    if not isinstance(value, dict):
        return None
    if not _nonempty_string(value.get("code")) or not _nonempty_string(value.get("message")):
        return None
    if not isinstance(value.get("hint"), str):
        return None
    return {key: value[key] for key in ("code", "message", "hint")}


def _title(node: dict) -> str:
    return _text(node.get("title")) or _text(node.get("text"))[:50]


def _geometry(node: dict) -> dict:
    return {
        "x": _finite_number(node.get("x")) or 0,
        "y": _finite_number(node.get("y")) or 0,
        "w": _finite_number(node.get("w")),
        "h": _finite_number(node.get("h")),
    }


def _project_prompt(node: dict) -> str:
    if node.get("type") == NODE_TYPE_PROMPT and isinstance(node.get("text"), str):
        return node["text"][:80]
    if node.get("type") == NODE_TYPE_LOOP:
        # smartLoopPromptFieldValues/setSmartLoopPromptFieldValues store a list
        # of strings in variablePrompts, with variablePrompt as legacy fallback;
        # there is no stored loopPromptFields object/HTML structure to stringify.
        fields = node.get("variablePrompts")
        if isinstance(fields, list) and fields:
            # Bound intermediate text as well as the result. Never expand tokens,
            # read upstream nodes, inject defaults, or resurrect an old runPrompt.
            preview = ""
            first = True
            for value in fields:
                if not isinstance(value, str):
                    continue
                if not first:
                    preview += "\n"
                preview += value[:80 - len(preview)]
                first = False
                if len(preview) >= 80:
                    break
            return preview
        if isinstance(node.get("variablePrompt"), str):
            return node["variablePrompt"][:80]
    for key in ("promptDraftText", "prompt", "runPrompt", "text"):
        value = node.get(key)
        if isinstance(value, str):
            return value[:80]  # Explicit blank is the current editable value.
    return ""


def _asset_id(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value if _ASSET_ID.fullmatch(value) else None


def _project_group_image_occurrences(group: dict) -> Iterator[str | None]:
    for image in _list(group.get("images")):
        if not isinstance(image, dict):
            continue
        asset_id = _asset_id(image.get("asset_id"))
        # A legacy URL-only image makes the group nonempty, but has no ID to disclose.
        if asset_id is not None or _nonempty_string(image.get("url")):
            yield asset_id


def count_projected_group_images(group: dict) -> int:
    """Count direct saved image occurrences, not distinct assets or member-node images."""
    return sum(1 for _ in _project_group_image_occurrences(group))


def project_agent_video_node(node: dict) -> dict:
    tasks = node.get('pendingTasks')
    if not isinstance(tasks, list):
        return node
    public = [
        {key: value for key, value in task.items() if key not in {'provider_task', 'requestPayload', 'video_submission_state'}}
        if isinstance(task, dict) and task.get('kind') == 'video'
        and isinstance(task.get('requestPayload'), dict) and task['requestPayload'].get('agent_video_owner')
        else task
        for task in tasks
    ]
    return {**node, 'pendingTasks': public}


def project_group_node_detail(node: dict) -> dict:
    """Disclose only asset IDs from group images without adding an absent field (#558)."""
    node = project_agent_video_node(node)
    if node.get("type") != NODE_TYPE_GROUP or "images" not in node:
        return node
    return {**node, "images": [
        {"asset_id": asset_id} for asset_id in _project_group_image_occurrences(node) if asset_id is not None
    ]}


def _project_refs(node: dict, edges) -> list[dict]:
    if edges:
        return [
            {"n": ref["n"], "role": ref["role"], "asset_id": ref["asset_id"]}
            for ref in numbered_refs(sorted(edges, key=managed_order))
            if ref["enabled"]
        ]
    # Legacy nodes may still carry the saved reference projection.
    refs = []
    if "reference_asset_ids" in node:
        # Presence is authoritative even for [] or malformed legacy values.
        for value in _list(node["reference_asset_ids"]):
            asset_id = _asset_id(value)
            if asset_id:
                refs.append({"n": len(refs) + 1, "role": "general", "asset_id": asset_id})
    else:
        for value in _list(node.get("runInputRefs")):
            if not isinstance(value, dict):
                continue
            asset_id = _asset_id(value.get("asset_id"))
            if not asset_id:
                continue
            role = value.get("role")
            role = role if isinstance(role, str) and role in ROLES else "general"
            refs.append({"n": len(refs) + 1, "role": role, "asset_id": asset_id})
    return refs


def _saved_string(value: Any) -> str | None:
    return value.strip() if _nonempty_string(value) else None


def _count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def _saved_ratio(value: Any) -> str | None:
    value = _saved_string(value)
    match = _RATIO.fullmatch(value) if value is not None else None
    if match and all(math.isfinite(float(part)) and float(part) > 0 for part in match.groups()):
        return value
    return None


def _project_run(node: dict) -> dict:
    settings = node.get("runSettings")
    settings = settings if isinstance(settings, dict) else {}
    aspect_ratio = _saved_ratio(settings.get("aspect_ratio"))
    if aspect_ratio is None:
        ratio = settings.get("ratio")
        if isinstance(ratio, str):
            if ratio in ("custom", "source"):
                aspect_ratio = _saved_ratio(settings.get("customRatio"))
            else:
                aspect_ratio = _RATIO_PRESETS.get(ratio)
    return {
        "model": _saved_string(settings.get("model")) or _saved_string(node.get("model")),
        "aspect_ratio": aspect_ratio or _saved_ratio(node.get("aspect_ratio")),
        "count": _count(settings.get("count")) or _count(node.get("count")),
    }


def _read_options(value: Any) -> dict:
    if value is None:
        return {}
    if not isinstance(value, dict) or value.keys() - _READ_KEYS:
        raise agent_error(
            400, "INVALID_ARGUMENT", "Unrecognized canvas node read options.",
            "Pass only query, type, status, starred, limit, or cursor as read options.",
        )
    options = dict(value)
    rules = {
        "query": (lambda v: isinstance(v, str) and len(v) <= 200, "a literal string up to 200 characters"),
        "type": (lambda v: isinstance(v, str) and v in _READ_TYPES, ", ".join(sorted(_READ_TYPES))),
        "status": (lambda v: isinstance(v, str) and v in _READ_STATUSES, ", ".join(sorted(_READ_STATUSES))),
        "starred": (lambda v: type(v) is bool, "true or false"),
        "limit": (lambda v: type(v) is int and 1 <= v <= 200, "an integer from 1 through 200"),
    }
    for key, (valid, expected) in rules.items():
        if key in options and not valid(options[key]):
            raise agent_error(400, "INVALID_ARGUMENT", f"Invalid {key}.", f"Pass {expected}, or omit {key}.")
    if "query" in options:
        options["query"] = options["query"].casefold()
    return options


def _read_type(node: dict) -> str:
    stored = _text(node.get("type"))
    return _LEGACY_READ_TYPES.get(stored, stored)


def _matches_query(node: dict, query: str, kind: str) -> bool:
    # Do not search previews, expand prompts, or concatenate unrelated fields.
    if any(query in _text(node.get(key)).casefold() for key in (
        "title", "text", "body", "prompt", "promptDraftText", "runPrompt", "variablePrompt",
    )):
        return True
    if any(query in _text(value).casefold() for value in _list(node.get("variablePrompts"))):
        return True
    return kind == NODE_TYPE_CONVERSATION and any(
        query in _text(message.get(key)).casefold()
        for message in _list(node.get("messages")) if isinstance(message, dict)
        for key in ("text", "content")
    )


def _latest_result_history(canvas: dict) -> dict[str, str]:
    # Project settlements can clear the pending markers without storing a node
    # failure; only the latest receipt for the result owner may supply that state.
    latest = {}
    for record in _list(canvas.get("history")):
        if not isinstance(record, dict):
            continue
        node_id = _nonempty_string(record.get("result_node_id"))
        status = _nonempty_string(record.get("status"))
        if node_id is None or status is None:
            continue
        at = (_finite_number(record.get("completed_at")) or _finite_number(record.get("created_at"))
              or _finite_number(record.get("createdAt")) or 0)
        if node_id not in latest or at >= latest[node_id][0]:
            latest[node_id] = (at, status)
    return {node_id: status for node_id, (_, status) in latest.items()}


def _read_status(node: dict, images: list[dict], history_status: str) -> str:
    states = {_text(node.get(key)) for key in ("status", "generationState", "agentStatus")}
    tasks = [task for task in _list(node.get("pendingTasks")) if isinstance(task, dict) and task.get("taskId")]
    # Failed retrieval keeps the original marker/count for retry, not for live generation.
    failed_downloads = sum(
        isinstance(task.get("download"), dict) and task["download"].get("status") == "download_failed"
        for task in tasks
    )
    pending = len(tasks) > failed_downloads if tasks else node.get("pending")
    if (states & {"running", "pending", "queued", "generating"} or pending
            or node.get("running") or node.get("queued")
            or any(isinstance(item, dict) and item.get("idempotencyKey")
                   for item in _list(node.get("generationSubmissions")))):
        return "running"
    # Available results win over a stale failure or a partially failed batch.
    if any(not image.get("loopInputPreview") and (
        _nonempty_string(image.get("url")) or _nonempty_string(image.get("asset_id"))
    ) for image in images):
        return "result"
    old_input = node.get("inputImage")
    if (node.get("type") == "smart-container" and not images and isinstance(old_input, dict)
            and _nonempty_string(old_input.get("url"))):
        return "result"
    if states & {"succeeded", "complete", "result"} and node.get("resultDeleted") is not True:
        return "result"
    saved_failure = any(
        isinstance(task, dict) and task.get("taskId") for task in _list(node.get("failedGenerationTasks"))
    ) or any(
        isinstance(task, dict) and task.get("failed") and task.get("recoverTaskId")
        for task in _list(node.get("recoveredGenerationTasks"))
    )
    if (states & _FAILURE_STATES or failed_downloads or saved_failure
            or (history_status in _FAILURE_STATES and node.get("resultDeleted") is not True)):
        return "failed"
    return "empty"


def _matches_read(node: dict, options: dict, history_status: str) -> bool:
    kind = _read_type(node)
    if "type" in options and options["type"] != kind:
        return False
    if "query" in options and not _matches_query(node, options["query"], kind):
        return False
    if "starred" in options or "status" in options:
        images = [image for image in _list(node.get("images")) if isinstance(image, dict)]
        # #89: top-level markedAssetIds and curated are derived, not mark sources.
        if "starred" in options and options["starred"] != any(image.get("marked") for image in images):
            return False
        if "status" in options and options["status"] != _read_status(node, images, history_status):
            return False
    return True


def _cursor_context(canvas: dict, project_id: Any, binding: dict) -> tuple[dict, int]:
    project = (_nonempty_string(project_id) if project_id is not None
               else _nonempty_string(canvas.get("project_id")) or _nonempty_string(canvas.get("id")))
    revision = canvas.get("revision")
    if project is None or type(revision) is not int or revision < 0:
        raise agent_error(
            400, "INVALID_ARGUMENT", "Pagination requires a project and a canvas revision.",
            "Open the project canvas and call canvas.list_nodes again without cursor.",
        )
    return {**binding, "project_id": project}, revision


def project_group_member_ids(group: dict, existing_ids: Collection[str]) -> list[str]:
    """Retain unique direct members, even if another group is their canonical parent."""
    group_id = _nonempty_string(group.get("id"))
    members = []
    seen = set()
    for item in _list(group.get("items")):
        item_id = _nonempty_string(item)
        if item_id is not None and item_id != group_id and item_id in existing_ids and item_id not in seen:
            seen.add(item_id)
            members.append(item_id)
    return members


def project_nodes(
    canvas: dict, *, group_id=None, fields=None, created_by=None, read_options=None, project_id=None,
) -> dict:
    """Project saved nodes and direct group contents without modifying the canvas.

    ``fields=None`` returns all blocks, [] only summary; summary is always
    present. Optional None values mean omitted (explicit null is a transport
    validation concern). Legacy filters use immutable normalized ownership and
    the first valid containing group in canvas order, never geometry or recursion.
    With no read options, preserve the pre-pagination response. New options
    return the total match count even when only a page is projected. Canonical
    status filters are running (active work), result (present output or explicit
    success), failed (saved failure), then empty; first applicable wins.
    """
    selected = _validate_fields(fields)
    if group_id is not None and _nonempty_string(group_id) is None:
        raise agent_error(
            400, "INVALID_ARGUMENT", "group_id must be a nonblank string.",
            "Use a group ID from canvas.list_nodes, or omit group_id.",
        )
    if created_by is not None and (
        not isinstance(created_by, str) or created_by not in ("agent", "user")
    ):
        raise agent_error(
            400, "INVALID_ARGUMENT", "created_by must be agent or user.",
            "Pass agent or user, or omit created_by.",
        )

    canvas = canvas if isinstance(canvas, dict) else {}
    options = _read_options(read_options)
    limit = options.get("limit")
    offset = 0
    binding = {
        "group_id": group_id, "created_by": created_by, "fields": sorted(selected),
        **{key: value for key, value in options.items() if key != "cursor"},
    } if limit is not None or "cursor" in options else {}
    if "cursor" in options:
        cursor_binding, revision = _cursor_context(canvas, project_id, binding)
        offset = read_cursor_offset(options["cursor"], scope=_READ_SCOPE, binding=cursor_binding,
                                    revision=revision, restart_hint=_RESTART_READ)
    history_status = _latest_result_history(canvas) if "status" in options else {}
    nodes = []
    by_id = {}
    group_nodes = {}
    # Index identity/group order once. The first occurrence of a duplicate ID
    # defines lookup identity; malformed entries cannot become group members.
    for node in _list(canvas.get("nodes")):
        if not isinstance(node, dict):
            continue
        nodes.append(node)
        node_id = _nonempty_string(node.get("id"))
        if node_id is not None and node_id not in by_id:
            by_id[node_id] = node
            if node.get("type") == NODE_TYPE_GROUP:
                group_nodes[node_id] = node

    if group_id is not None:
        if group_id not in by_id:
            raise agent_error(
                404, "NODE_NOT_FOUND", f"Group node not found: {group_id}",
                "Call canvas.list_nodes to find an existing group ID.",
                details={"group_id": group_id},
            )
        if group_id not in group_nodes:
            raise agent_error(
                400, "INVALID_ARGUMENT", "group_id does not identify a group node.",
                "Use the ID of a group from canvas.list_nodes.",
                details={"group_id": group_id},
            )

    parent = {}
    members = {}
    for current_id, group in group_nodes.items():
        members[current_id] = project_group_member_ids(group, by_id)
        for item_id in members[current_id]:
            parent.setdefault(item_id, current_id)

    incoming = defaultdict(list)
    outgoing = defaultdict(list)
    reference_edges = defaultdict(list)
    for edge in _list(canvas.get("connections")):
        if not isinstance(edge, dict):
            continue
        source = _nonempty_string(edge.get("from"))
        target = _nonempty_string(edge.get("to"))
        if source is not None and target is not None:
            outgoing[source].append(target)
            incoming[target].append(source)
            if managed_edge(edge, target):
                reference_edges[target].append(edge)

    summaries = []
    total_matched = 0
    for node in nodes:
        node_id = _text(node.get("id"))
        parent_id = parent.get(node_id)
        if group_id is not None and parent_id != group_id:
            continue
        ownership = _ownership(node)
        if created_by is not None and ownership["createdBy"] != created_by:
            continue
        if options and not _matches_read(node, options, history_status.get(node_id, "")):
            continue
        total_matched += 1
        if total_matched <= offset or (limit is not None and len(summaries) >= limit):
            continue
        summary = {
            "id": node_id,
            "type": _text(node.get("type")),
            "title": _title(node),
            **_geometry(node),
            "group_id": parent_id,
            **ownership,
            "agentStatus": node.get("agentStatus") if isinstance(node.get("agentStatus"), str) else None,
            "lastFailure": _last_failure(node.get("lastFailure")),
            "incoming": list(incoming.get(node_id, ())),
            "outgoing": list(outgoing.get(node_id, ())),
            "status": _text(node.get("status")) or _text(node.get("generationState")),
        }
        if "prompt" in selected:
            summary["prompt_preview"] = _project_prompt(node)
        if "refs" in selected:
            summary["refs"] = _project_refs(node, reference_edges.get(node_id))
        if "run" in selected:
            summary["run"] = _project_run(node)
        summaries.append(summary)

    groups = []
    for current_id, group in group_nodes.items():
        if group_id is not None and current_id != group_id:
            continue
        ownership = _ownership(group)
        groups.append({
            "id": current_id,
            "type": NODE_TYPE_GROUP,
            "title": _title(group),
            **_geometry(group),
            "items": list(members[current_id]),
            "createdBy": ownership["createdBy"],
            "agentNodeId": ownership["agentNodeId"],
            "refFrame": group.get("refFrame") is True,
            "chatFrame": group.get("chatFrame") is True,
            **({"layoutFrame": True} if group.get("layoutFrame") is True and not group.get("chatFrame") else {}),
            "image_count": count_projected_group_images(group),
        })
    result = {"nodes": summaries, "count": len(summaries), "groups": groups}
    if options:
        next_cursor = None
        next_offset = offset + len(summaries)
        if next_offset < total_matched:
            cursor_binding, revision = _cursor_context(canvas, project_id, binding)
            next_cursor = encode_read_cursor(scope=_READ_SCOPE, binding=cursor_binding,
                                             revision=revision, offset=next_offset)
        result.update(total_matched=total_matched, next_cursor=next_cursor)
    return result
