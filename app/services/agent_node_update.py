"""Patch semantics and immutable binding for Agent node updates."""
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
import math

from app.constants import NODE_TYPE_AGENT
from app.services import agent_image_settings, agent_layout
from app.services.agent_errors import agent_error
from app.services.agent_confirmation import Origin, validate_pending
from app.services.agent_ops_context import AgentOpsContext, current_agent_ops_context
from app.services.agent_ops_delta import _equal
from app.services.agent_tools_manifest import UPDATABLE_NODE_FIELDS


def prepare_update_patch(updates, *, allowed_fields=UPDATABLE_NODE_FIELDS, strict=False):
    updates = deepcopy(updates)
    if not isinstance(updates, dict):
        raise agent_error(400, "INVALID_ARGUMENT", "updates must be an object",
                          "canvas.update_node 的 updates 需是 {字段: 值} 对象。")
    # Manifest is the authority; neither transport may grant hidden-field writes.
    illegal = sorted(str(key) for key in updates if key not in allowed_fields)
    if illegal:
        writable = "/".join(sorted(allowed_fields)) if strict else "title/text/prompt/x/y/w/h/status/runSettings"
        raise agent_error(
            400, "INVALID_ARGUMENT",
            "update_node 字段白名单外的键被拒: " + ",".join(illegal),
            f"只可改 {writable}；先调用 canvas.get_node 查看当前字段。",
            details={"rejected_keys": illegal})
    for key in ("x", "y", "w", "h"):
        if key in updates and (isinstance(updates[key], bool) or not isinstance(updates[key], (int, float))):
            raise agent_error(400, "INVALID_ARGUMENT", f"{key} must be a number",
                              f"{key} 需是数字；重新传入。")
    if strict:
        # Legacy callers keep their original type tolerance; new batches follow the typed schema.
        for key in ("x", "y", "w", "h"):
            value = updates.get(key)
            if isinstance(value, float) and not math.isfinite(value):
                raise agent_error(400, "INVALID_ARGUMENT", f"{key} must be a finite number")
        for key in ("title", "text", "prompt", "status"):
            if key in updates and not isinstance(updates[key], str):
                raise agent_error(400, "INVALID_ARGUMENT", f"{key} must be a string")
    run_patch = agent_image_settings.validate_patch(updates["runSettings"]) if "runSettings" in updates else None
    if strict and (not updates or (updates.keys() == {"runSettings"} and not run_patch)):
        raise agent_error(400, "INVALID_ARGUMENT", "Node patch cannot be empty")
    return updates, run_patch


def materialize_update_patch(before, updates, run_patch, *, canvas=None):
    fields = {key: value for key, value in updates.items() if key != "runSettings"}
    prev = {key: before.get(key) for key in fields}
    if run_patch is not None:
        from app.services.agent_model_catalog import validate_agent_image_model_selection

        stored = before.get("runSettings")
        if stored is not None and not isinstance(stored, dict):
            raise agent_image_settings.invalid("Saved runSettings is not an object")
        validate_agent_image_model_selection(run_patch, saved=stored)
        merged, prev["runSettings"] = agent_image_settings.merge_patch(stored or {}, run_patch)
        if (agent_image_settings.SPEC_FIELDS | agent_image_settings.BACKGROUND_EDIT_FIELDS) & run_patch.keys():
            from app.services.agent_image_spec_validation import (
                load_spec_providers, require_edited_background_format, validate_spec_patch,
            )

            if canvas is None:
                raise agent_image_settings.invalid("Image spec writes require the effective canvas snapshot")
            written, providers = {**before, **fields, "runSettings": merged}, load_spec_providers()
            require_edited_background_format(written, canvas, providers, run_patch)
            validate_spec_patch(written, canvas, providers, run_patch)
        if not _equal(stored or {}, merged):
            fields["runSettings"] = merged
    return {key: value for key, value in fields.items()
            if key not in before or not _equal(before[key], value)}, prev


def _update_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _update_sha(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def has_update_actor(canvas, actor):
    return any(isinstance(node, dict) and node.get("id") == actor and node.get("type") == NODE_TYPE_AGENT
               for node in canvas.get("nodes", []))


def bind_update_context(project_id, tool, canvas):
    context = current_agent_ops_context()
    if not (context and context.project_id == project_id and context.agent_node_id and context.tool == tool):
        raise agent_error(400, "INVALID_ARGUMENT", "Matching Agent context is required to update a node")
    if not has_update_actor(canvas, context.agent_node_id):
        raise agent_error(404, "NODE_NOT_FOUND", "Updating Agent node does not exist",
                          details={"node_id": context.agent_node_id})
    from app.services.agent_host import agent_host_manager as host
    session = host.conversation_session(project_id, context.agent_node_id)
    return context, Origin.capture(session, context.turn_id) if session else None


@dataclass(frozen=True)
class BoundNodeUpdate:
    project_id: str
    node_id: str
    context: AgentOpsContext
    _before_json: str
    _patch_json: str
    _origin: Origin | None

    @classmethod
    def capture(cls, project_id, node_id, before, patch, canvas):
        context, origin = bind_update_context(project_id, "canvas.update_node", canvas)
        return cls(project_id, node_id, context, _update_json(before), _update_json(patch), origin)

    @property
    def patch(self):
        # Event consumers and callers must never receive the sealed mutable object.
        return json.loads(self._patch_json)

    @property
    def requires_confirmation(self):
        return not agent_layout.owned(json.loads(self._before_json), self.context.agent_node_id)

    def verify(self, canvas):
        target = next((node for node in canvas.get("nodes", []) if node.get("id") == self.node_id), None)
        if (current_agent_ops_context() is not self.context or not has_update_actor(canvas, self.context.agent_node_id)
                or target is None
                or _update_sha(_update_json(target)) != _update_sha(self._before_json)
                or (self._origin is not None and not self._origin.valid())):
            raise agent_error(409, "CONFIRM_STALE", "Bound node update inputs changed",
                              "重新读取节点并重新确认；不要复用旧批准。", details={"node_id": self.node_id})
        validate_pending(self.project_id, canvas)
        return target

    def mutations(self, canvas, updated_at):
        target = self.verify(canvas)
        return [{"op": "upsert_node", "node": {**target, **self.patch, "updated_at": updated_at}}]

    def parameters(self):
        before = json.loads(self._before_json)
        patch = self.patch
        return {
            "project_id": self.project_id, "agent_node_id": self.context.agent_node_id,
            "tool": self.context.tool, "op_id": self.context.op_id, "node_id": self.node_id,
            "before_sha256": _update_sha(self._before_json), "patch_sha256": _update_sha(self._patch_json),
            "patch": patch, "fields": sorted(patch),
            "before": {key: {"present": True, "value": before[key]} if key in before else {"present": False}
                       for key in sorted(patch)},
        }
