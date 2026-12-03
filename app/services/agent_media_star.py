"""Set output stars with the canvas UI's asset-wide scope."""
from copy import deepcopy
from dataclasses import dataclass

from fastapi import HTTPException

from app.services.agent_confirmation import validate_pending
from app.services.agent_errors import agent_error
from app.services.agent_layout import owned
from app.services.agent_node_update import _update_json, bind_update_context, has_update_actor
from app.services.agent_ops_context import current_agent_ops_context
from app.services.agent_ops_delta import _equal
from app.services.agent_refs import identifier, invalid, require_object, validate_asset_id
from firefly_projects import InvalidMutation, ProjectNotFound, RevisionConflict, path_is_within


_STAR_TOOL = "media.star"
_STAR_CAS_ATTEMPTS = 8


def _parse_star_items(args):
    require_object(args, _STAR_TOOL, required=("items",))
    items = args["items"]
    if not isinstance(items, list) or not 1 <= len(items) <= 200:
        raise invalid("items must contain 1 to 200 star requests")

    normalized, pairs, desired = [], set(), {}
    for row in items:
        require_object(row, "star item", required=("node_id", "asset_id", "starred"))
        node_id = identifier(row["node_id"], "node_id")
        asset_id = validate_asset_id(row["asset_id"])
        starred = row["starred"]
        if type(starred) is not bool:
            raise invalid("starred must be a boolean")
        if (node_id, asset_id) in pairs:
            raise invalid("Duplicate star request for one node and asset")
        if asset_id in desired and desired[asset_id] != starred:
            raise invalid("Conflicting star requests for the same asset")
        pairs.add((node_id, asset_id))
        desired[asset_id] = starred
        normalized.append({"node_id": node_id, "asset_id": asset_id, "starred": starred})
    return normalized, desired


def _star_asset_missing(row):
    return agent_error(404, "ASSET_NOT_FOUND", "Requested asset is not an available output of the node",
                       "先查看该节点的输出资产，再传入 asset_id。",
                       details={"node_id": row["node_id"], "asset_id": row["asset_id"]})


def _check_star_asset_files(store, project_id, items):
    # Unlike media_record(), validation must not repair/seal the index of a rejected batch.
    index = store._load_media_index(project_id, repair=False)["items"]
    media_root = store._safe_project_path(store._project_directory(project_id), "media")
    for row in {item["asset_id"]: item for item in items}.values():
        record = index.get(row["asset_id"])
        if not isinstance(record, dict):
            raise _star_asset_missing(row)
        path = (media_root / str(record.get("filename") or "")).resolve()
        if not path_is_within(media_root, path) or not path.is_file():
            raise _star_asset_missing(row)


def _star_ui_boolean(value):
    # Legacy JSON object/array flags are truthy in JavaScript, including when empty.
    return isinstance(value, (dict, list)) or bool(value)


@dataclass
class _StarPlan:
    mutations: list[dict]
    targets: list[dict]
    binding: str

    @property
    def protected(self):
        return any(target["protected"] for target in self.targets)


def _plan_star_marks(canvas, actor, items, desired):
    nodes = {node["id"]: node for node in canvas.get("nodes", [])}
    occurrences = {}
    for node_id, node in nodes.items():
        images = node.get("images")
        if not isinstance(images, list):
            continue
        for index, image in enumerate(images):
            asset = image.get("asset_id") if isinstance(image, dict) else None
            if isinstance(asset, str) and asset in desired:
                occurrences.setdefault(node_id, {}).setdefault(asset, []).append(index)

    for row in items:
        node_id = row["node_id"]
        if node_id not in nodes:
            raise agent_error(404, "NODE_NOT_FOUND", "Requested star node does not exist",
                              "先调用 canvas.list_nodes 查看最新节点。", details={"node_id": node_id})
        if row["asset_id"] not in occurrences.get(node_id, {}):
            raise _star_asset_missing(row)

    mutations, targets, selected, authority = [], [], {}, {}
    for node_id, assets in sorted(occurrences.items()):
        node = nodes[node_id]
        original = node["images"]
        # Seal selected occurrences (including already-matching copies), not their array indices.
        selected[node_id] = {asset: [original[index] for index in indices] for asset, indices in assets.items()}
        images, curated, actions = original, node.get("curated"), []
        set_curated = False
        for asset, starred in desired.items():
            indices = assets.get(asset, ())
            # setMarkedImage only touches nodes with a mismatching copy, then sets every copy there.
            if not any(_star_ui_boolean(original[i].get("marked")) != starred for i in indices):
                continue
            if images is original:
                images = deepcopy(original)
            for index in indices:
                if starred:
                    images[index]["marked"] = True
                else:
                    images[index].pop("marked", None)
            marked = any(isinstance(image, dict) and _star_ui_boolean(image.get("marked")) for image in images)
            if _star_ui_boolean(curated) != marked:
                curated, set_curated = marked, True
            actions.append({"asset_id": asset, "starred": starred, "occurrences": len(indices)})
        if actions:
            updated = {**node, "images": images}
            if set_curated:
                updated["curated"] = curated
            mutations.append({"op": "upsert_node", "node": updated})
            protected = not owned(node, actor)
            targets.append({"node_id": node_id, "title": node.get("title") or node_id,
                            "protected": protected, "marks": actions})
            # Bind takeover, not its timestamp: another mark can update the timestamp
            # on an already-protected card without changing the approved authority.
            authority[node_id] = [
                node.get("type"), node.get("createdBy"), node.get("agentNodeId"),
                node.get("userTouchedAt") is not None, node.get("promptEditedByUser"),
                bool(node.get("locked")), protected,
            ]
    return _StarPlan(mutations, targets, _update_json({"authority": authority, "selected": selected}))


def _star_changed(protected):
    return agent_error(409, "CONFIRM_STALE" if protected else "CANVAS_CONFLICT",
                       "Selected star occurrences or target permissions changed",
                       "查看最新标记和节点归属后重新发起，不复用旧批准。", retryable=not protected)


def _verify_star_plan(project_id, canvas, context, origin, items, desired, bound):
    if (current_agent_ops_context() is not context or not has_update_actor(canvas, context.agent_node_id)
            or (origin is not None and not origin.valid())):
        raise _star_changed(bound.protected)
    validate_pending(project_id, canvas)
    try:
        plan = _plan_star_marks(canvas, context.agent_node_id, items, desired)
    except HTTPException as exc:
        raise _star_changed(bound.protected) from exc
    if plan.binding != bound.binding:
        raise _star_changed(bound.protected)
    return plan


def _preview_star_mutations(store, project_id, canvas, mutations):
    nodes = {node["id"]: node for node in canvas["nodes"]}
    for mutation in mutations:
        intended = mutation["node"]
        preview = {"project_id": project_id, "nodes": [nodes[intended["id"]]]}
        try:
            store._apply_mutation(preview, mutation, trusted_agent_bindings=False)
        except InvalidMutation as exc:
            raise agent_error(409, "CANVAS_CONFLICT", "Store rejected the star patch",
                              "检查目标节点的最新状态和媒体记录后再试。") from exc
        if not _equal(preview["nodes"], [intended]):
            raise agent_error(409, "CANVAS_CONFLICT", "Store normalization would change non-star fields",
                              "检查该节点的最新状态后再试。")


async def media_star_core(project_id: str, args: dict) -> dict:
    from app.routers import api_agent_tools as api

    items, desired = _parse_star_items(args)
    store = api._app_main.FIREFLY_PROJECT_STORE
    if store is None:
        api._validate_project(project_id)
    with store._lock:
        try:
            snapshot, _ = store.agent_inverse_snapshot(project_id)
        except ProjectNotFound as exc:
            raise agent_error(404, "PROJECT_NOT_FOUND", "Project does not exist") from exc
        context, origin = bind_update_context(project_id, _STAR_TOOL, snapshot)
        if context.args != {"items": items}:
            raise invalid("Star items do not match the bound Agent operation")
        bound = _plan_star_marks(snapshot, context.agent_node_id, items, desired)
        _check_star_asset_files(store, project_id, items)
    result = {"success": True, "items": items}
    if not bound.mutations:
        return result

    target_ids = [target["node_id"] for target in bound.targets]
    if bound.protected:
        lines = [
            f"{_update_json(target['title'])} ({target['node_id']})：" + "、".join(
                f"{'设星标' if mark['starred'] else '取消星标'} {mark['asset_id']}（{mark['occurrences']} 处）"
                for mark in target["marks"])
            for target in bound.targets
        ]
        decision = await api.request_confirmation_core(
            project_id, context.agent_node_id, _STAR_TOOL,
            {"op_id": context.op_id, "items": deepcopy(items), "targets": deepcopy(bound.targets)},
            "是否修改以下节点的星标（含受保护节点）？\n" + "\n".join(lines),
            api.AGENT_WRITE_CONFIRM_TIMEOUT_SECONDS, allow_automatic=False, prepared_target_node_ids=list(target_ids),
        )
        if not decision.get("approved"):
            if decision.get("reason") == "pending":
                return decision
            if decision.get("reason") == "rejected":
                raise agent_error(409, "CONFIRM_REJECTED", "User rejected the star operation",
                                  "不要自行重试；先询问用户。", retryable=False)
            raise _star_changed(True)

    with store._lock:
        canvas = store.canvas(project_id)
        plan = _verify_star_plan(project_id, canvas, context, origin, items, desired, bound)
        _preview_star_mutations(store, project_id, canvas, plan.mutations)
        # Keep the confirmation snapshot check until admission. After the start
        # broadcast only the sealed scope can be retried, against the current canvas.
        validate_pending(project_id, canvas, admit=True)
        updated_at = canvas.get("updated_at")
    persisted = {}
    try:
        await api._broadcast_canvas_updated(project_id, source="agent", updated_at=updated_at,
                                            op_id=context.op_id, touched_node_ids=target_ids, phase="start")
        for attempt in range(_STAR_CAS_ATTEMPTS):
            try:
                with store._lock:
                    canvas = store.canvas(project_id)
                    plan = _verify_star_plan(project_id, canvas, context, origin, items, desired, bound)
                    _preview_star_mutations(store, project_id, canvas, plan.mutations)
                    api._apply_journaled(store, project_id, plan.mutations, canvas["revision"],
                                         False, context, persisted=persisted)
                break
            except RevisionConflict as exc:
                if attempt == _STAR_CAS_ATTEMPTS - 1:
                    raise agent_error(409, "CANVAS_CONFLICT", "Star operation could not reach a current revision",
                                      "查看画布的新状态后再试。") from exc
    finally:
        await api._broadcast_canvas_updated(project_id, source="agent", updated_at=persisted.get("updated_at") or updated_at,
                                            op_id=context.op_id, touched_node_ids=persisted.get("touched_node_ids", []),
                                            phase="end")

    receipt = api._operation_receipts(store, project_id, {context.op_id})
    return {**result, "op_id": context.op_id, "touched_node_ids": receipt[context.op_id]}
