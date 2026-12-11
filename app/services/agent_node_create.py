"""Preflight the extended canvas.create_node inputs without changing legacy create."""
from contextlib import contextmanager
from math import isfinite

from fastapi import HTTPException

from app.services import agent_image_settings, agent_refs
from app.services.agent_errors import agent_error
from app.services.agent_tools_manifest import NODE_CREATE_EXTRAS

_CARD_FIELDS = {"type", "title", "text", "prompt", "x", "y", "w", "h", "runSettings"}


def is_extended_node_creation(node):
    return bool(NODE_CREATE_EXTRAS & node.keys())


def invalid_node_creation(message, *, field):
    return agent_error(400, "INVALID_ARGUMENT", message, "检查建节点参数后重试。", details={"field": field})


@contextmanager
def at_node_creation_item(index, field):
    try:
        yield
    except HTTPException as exc:
        if isinstance(exc.detail, dict):
            details = exc.detail.setdefault("details", {})
            details.setdefault("field", field)
            if index is not None:
                details.setdefault("index", index)
        raise


def _parse_node_creation_item(row, index):
    if not isinstance(row, dict):
        raise invalid_node_creation("Node must be an object", field="nodes")
    allowed = _CARD_FIELDS | {"group_id", "refs"} | ({"key"} if index is not None else set())
    if rejected := sorted(row.keys() - allowed):
        raise invalid_node_creation(f"Unsupported create_node field: {rejected[0]}", field=rejected[0])
    kind = row.get("type")
    if not isinstance(kind, str) or not kind.strip():
        raise invalid_node_creation("node.type must be a nonblank string", field="type")
    if kind in ("smart-conversation", "conversation"):
        raise agent_error(410, "CONVERSATION_NODE_RETIRED", "对话节点已停用",
                          "请使用画布的对话面板；已有对话节点仍可读取。", details={"field": "type"})
    for field in ("title", "text", "prompt", "key", "group_id"):
        if field in row and (not isinstance(row[field], str) or
                             (field in ("key", "group_id") and not row[field].strip())):
            raise invalid_node_creation(f"{field} must be a {'nonblank ' if field in ('key', 'group_id') else ''}string",
                                        field=field)
    for field in ("x", "y", "w", "h"):
        if field in row:
            value = row[field]
            try:
                valid = type(value) in (int, float) and isfinite(value)
            except OverflowError:
                valid = False
            if not valid:
                raise invalid_node_creation(f"{field} must be a finite number", field=field)
    card = {key: value for key, value in row.items() if key in _CARD_FIELDS}
    if "runSettings" in card:
        with at_node_creation_item(index, "runSettings"):
            from app.services.agent_model_catalog import validate_agent_image_model_selection

            patch = agent_image_settings.validate_patch(card["runSettings"])
            validate_agent_image_model_selection(patch)
            card["runSettings"], _ = agent_image_settings.merge_patch({}, patch)
    refs = row.get("refs", [])
    if not isinstance(refs, list):
        raise invalid_node_creation("refs must be an array", field="refs")
    if refs and kind not in agent_refs.IMAGE_TYPES:
        raise agent_error(400, "NODE_NOT_GENERATABLE", "Target is not an image generation node",
                          "选择可生成图片的节点。", details={"field": "refs"})
    for ref_index, ref in enumerate(refs):
        field = f"refs[{ref_index}]"
        with at_node_creation_item(index, field):
            source = ref.get("source") if isinstance(ref, dict) else None
            if isinstance(source, dict) and "key" in source:
                # An empty new card supplies live input, not an asset that can be ranked or disabled.
                if index is None or set(ref) != {"source"} or set(source) != {"key"}:
                    raise invalid_node_creation("A batch key reference accepts only source.key", field=field)
                with at_node_creation_item(index, f"{field}.source.key"):
                    agent_refs.identifier(source["key"], "source.key")
            else:
                agent_refs.parse_attachments({"node_id": "pending-create", "refs": [ref]})
    return card, row.get("key"), row.get("group_id"), refs


def parse_node_creation(args):
    batch = "nodes" in args
    rows = args.get("nodes") if batch else [args]
    if batch and (set(args) != {"nodes"} or not isinstance(rows, list) or not 1 <= len(rows) <= 50):
        raise invalid_node_creation("Pass one flat node or only nodes (an array of 1 to 50 objects)", field="nodes")
    keys = set()
    parsed = []
    for i, row in enumerate(rows):
        index = i if batch else None
        with at_node_creation_item(index, "nodes"):
            item = _parse_node_creation_item(row, index)
            key = item[1]
            if key is not None:
                if key in keys:
                    raise invalid_node_creation(f"Duplicate batch key: {key}", field="key")
                keys.add(key)
            parsed.append(item)
    for i, (_, key, _, refs) in enumerate(parsed):
        for ref_index, ref in enumerate(refs):
            source_key = ref["source"].get("key")
            if source_key is not None and (source_key == key or source_key not in keys):
                field = f"refs[{ref_index}].source.key"
                with at_node_creation_item(i, field):
                    raise invalid_node_creation("Batch source key must name another node in the batch", field=field)
    return batch, parsed


def validate_created_image_specs(cards, canvas, *, batch=False):
    """Validate after placement and references are present in the projected canvas."""
    checked = agent_image_settings.SPEC_FIELDS | agent_image_settings.BACKGROUND_EDIT_FIELDS
    explicit = [(i, card) for i, card in enumerate(cards) if checked & (card.get("runSettings") or {}).keys()]
    if not explicit:
        return
    from app.services.agent_image_spec_validation import (
        load_spec_providers, require_edited_background_format, validate_spec_patch,
    )

    providers = load_spec_providers()
    planned = {node["id"]: node for node in canvas["nodes"]}
    for i, card in explicit:
        with at_node_creation_item(i if batch else None, "runSettings"):
            require_edited_background_format(planned[card["id"]], canvas, providers, card["runSettings"])
            validate_spec_patch(planned[card["id"]], canvas, providers, card["runSettings"])
