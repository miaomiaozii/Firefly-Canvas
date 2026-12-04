"""Atomic, confirmation-bound node updates shared by Agent transports."""
from dataclasses import dataclass
import json

from app.constants import NODE_TYPE_GROUP
from app.services import agent_batch_prompt, agent_layout, agent_refs
from app.services.agent_confirmation import Origin, validate_pending
from app.services.agent_errors import agent_error
from app.services.agent_node_update import (
    _update_json, _update_sha, bind_update_context, has_update_actor,
    materialize_update_patch, prepare_update_patch,
)
from app.services.agent_ops_context import AgentOpsContext, current_agent_ops_context
from app.services.agent_ops_delta import _equal
from app.services.agent_tools_manifest import TOOLS

_TOOL = "canvas.update_nodes"
_MAX_NODES = 200
_PROMPT_FIELDS = frozenset({"text", "prompt"})
_PUBLIC_FIELDS = frozenset(next(tool["inputSchema"]["properties"] for tool in TOOLS
                                if tool["name"] == "canvas.update_node")) - {"node_id"}


def _parse_patch(patch):
    return prepare_update_patch(patch, allowed_fields=_PUBLIC_FIELDS, strict=True)


def _parse(args):
    args = agent_refs.require_object(args, "update_nodes", optional=("updates", "group_id", "patch"))
    if args.keys() == {"group_id", "patch"}:
        group_id = agent_refs.identifier(args["group_id"], "group_id")
        return group_id, _parse_patch(args["patch"])
    if args.keys() != {"updates"}:
        raise agent_refs.invalid("Provide either updates or group_id and patch")
    updates = args["updates"]
    if not isinstance(updates, list) or not 1 <= len(updates) <= _MAX_NODES:
        raise agent_refs.invalid(f"updates must contain 1..{_MAX_NODES} items")
    parsed, seen = [], set()
    for index, item in enumerate(updates):
        if not isinstance(item, dict) or "node_id" not in item:
            raise agent_refs.invalid(f"updates[{index}] must be an object with node_id and a patch")
        node_id = agent_refs.identifier(item["node_id"], f"updates[{index}].node_id")
        if node_id in seen:
            raise agent_refs.invalid(f"Duplicate node_id in updates[{index}]: {node_id}")
        seen.add(node_id)
        parsed.append((node_id, *_parse_patch({key: value for key, value in item.items() if key != "node_id"})))
    return None, parsed


def _batch_update_nodes_by_id(canvas):
    nodes = {}
    for node in canvas.get("nodes", []):
        if isinstance(node, dict) and isinstance(node.get("id"), str):
            nodes.setdefault(node["id"], node)
    return nodes


def _require_node(nodes, node_id):
    if node_id not in nodes:
        raise agent_error(404, "NODE_NOT_FOUND", f"Node not found: {node_id}",
                          "先调用 canvas.list_nodes 查看画布上的真实节点 ID。", details={"node_id": node_id})
    return nodes[node_id]


def _group_signature(group):
    return _update_sha(_update_json([group.get("created_at"), group.get("items")]))


def _group_members(group_id, group):
    if group.get("type") != NODE_TYPE_GROUP:
        raise agent_refs.invalid("group_id must identify a group node")
    items = group.get("items")
    if not isinstance(items, list) or not 1 <= len(items) <= _MAX_NODES:
        raise agent_refs.invalid(f"The group must have 1..{_MAX_NODES} direct members")
    if any(not isinstance(item, str) or not item.strip() or item == group_id for item in items):
        raise agent_refs.invalid("Group contains an invalid direct member ID")
    if len(items) != len(set(items)):
        raise agent_refs.invalid("Group contains duplicate direct member IDs")
    return items


def _prompt_patch(node, updates, patch):
    requested = updates.keys() & _PROMPT_FIELDS
    if not requested:
        return {}
    field = agent_batch_prompt._PROMPT_FIELDS.get(node.get("type"))
    if requested != {field}:
        raise agent_error(400, "INVALID_ARGUMENT", "Use text on smart-prompt or prompt on smart-image / smart-video",
                          "先调用 canvas.get_node 确认节点类型，再修改该类型的提示词字段。",
                          details={"node_id": node["id"]})
    edit, = agent_batch_prompt.preview({"nodes": [node]}, [{"node_id": node["id"], "prompt": updates[field]}])
    # An unchanged composer draft can still hide a different saved scalar (#398).
    if edit.before == edit.after and field not in patch:
        return {}
    return {key: value for key, value in agent_batch_prompt.prompt_update(node, edit.after).items()
            if key not in node or not _equal(node[key], value)}


def _field_values(node, keys):
    return {key: {"present": True, "value": node[key]} if key in node else {"present": False} for key in keys}


def _batch_update_stale(**details):
    return agent_error(409, "CONFIRM_STALE", "Bound node batch update inputs changed",
                       "重新读取节点并重新确认；不要复用旧批准。", details=details)


@dataclass(frozen=True)
class _Target:
    node_id: str
    before_sha256: str
    patch_json: str


@dataclass(frozen=True)
class _BoundBatch:
    context: AgentOpsContext
    origin: Origin | None
    targets: tuple[_Target, ...]
    group_id: str | None
    group_signature: str | None

    def verify(self, canvas):
        if (current_agent_ops_context() is not self.context
                or not has_update_actor(canvas, self.context.agent_node_id)
                or (self.origin is not None and not self.origin.valid())):
            raise _batch_update_stale()
        nodes = _batch_update_nodes_by_id(canvas)
        if self.group_id is not None:
            group = nodes.get(self.group_id)
            if group is None or group.get("type") != NODE_TYPE_GROUP or _group_signature(group) != self.group_signature:
                raise _batch_update_stale(group_id=self.group_id)
        for target in self.targets:
            node = nodes.get(target.node_id)
            if node is None or _update_sha(_update_json(node)) != target.before_sha256:
                raise _batch_update_stale(node_id=target.node_id)
        validate_pending(self.context.project_id, canvas)
        return nodes

    def mutations(self, canvas, updated_at):
        nodes = self.verify(canvas)
        return [{"op": "upsert_node", "node": {**nodes[target.node_id], **patch, "updated_at": updated_at}}
                for target in self.targets if (patch := json.loads(target.patch_json))]


async def update_nodes_core(project_id: str, args: dict) -> dict:
    from app.routers import api_agent_tools as api

    group_id, parsed = _parse(args)
    snapshot = api._open_canvas(project_id)
    context, origin = bind_update_context(project_id, _TOOL, snapshot)
    nodes = _batch_update_nodes_by_id(snapshot)
    group_signature = None
    if group_id is not None:
        group = _require_node(nodes, group_id)
        parsed = [(node_id, *parsed) for node_id in _group_members(group_id, group)]
        group_signature = _group_signature(group)

    targets, previous, review, protected = [], [], [], []
    fields = set()
    prompt_gate = False
    for node_id, updates, run_patch in parsed:
        node = _require_node(nodes, node_id)
        patch, prev = materialize_update_patch(node, updates, run_patch, canvas=snapshot)
        prompt_patch = _prompt_patch(node, updates, patch)
        prompt_gate |= bool(prompt_patch)
        patch.update(prompt_patch)
        previous.append({"node_id": node_id, "prev": prev})
        fields.update(patch)
        if not agent_layout.owned(node, context.agent_node_id):
            protected.append(node_id)
        target = _Target(node_id, _update_sha(_update_json(node)), _update_json(patch))
        targets.append(target)
        review_fields = updates.keys() | patch.keys()
        review.append({"node_id": node_id, "before_sha256": target.before_sha256,
                       "patch_sha256": _update_sha(target.patch_json),
                       "before": _field_values(node, review_fields),
                       "after": _field_values({**node, **patch}, review_fields)})

    result = {"success": True, "updates": previous}
    if not fields:
        return api._op_result(result)
    bound = _BoundBatch(context, origin, tuple(targets), group_id, group_signature)
    if protected or prompt_gate:
        # A prompt edit must not be auto-approved even if every target is owned (#398).
        params = {"project_id": project_id, "agent_node_id": context.agent_node_id, "tool": _TOOL,
                  "op_id": context.op_id, "fields": sorted(fields), "protected_node_ids": protected,
                  "updates": review, "prompt_confirmation": prompt_gate}
        if group_id is not None:
            params.update(group_id=group_id, membership_sha256=group_signature)
        message = f"修改 {len(targets)} 个节点，其中 {len(protected)} 个受保护；字段：{', '.join(sorted(fields))}。"
        if protected:
            message += f"\n受保护节点：{_update_json(protected)}"
        if prompt_gate:
            message += "\n此批修改包含提示词/正文，须人工确认。"
        message += "\n各节点修改前后值：\n" + "\n".join(
            _update_json({key: row[key] for key in ("node_id", "before", "after")}) for row in review)
        decision = await api.request_confirmation_core(
            project_id, context.agent_node_id, _TOOL, params, message, api.AGENT_WRITE_CONFIRM_TIMEOUT_SECONDS,
            allow_automatic=False, prepared_target_node_ids=[target.node_id for target in targets],
        )
        if not decision.get("approved"):
            if decision.get("reason") == "pending":
                return decision
            if decision.get("reason") == "rejected":
                raise agent_error(409, "CONFIRM_REJECTED", "Node batch update was not approved",
                                  "不要自行重试；如需重新发起请先询问用户。")
            raise _batch_update_stale()
    updated_at = api._app_main.now_ms()
    await api._apply_mutations_from_snapshot(project_id, lambda canvas: bound.mutations(canvas, updated_at),
                                             recheck_before_cas=bound.verify)
    return api._op_result(result)
