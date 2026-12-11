"""Prove explicit Agent image settings against the same route and wire as generation."""
from dataclasses import replace

from fastapi import HTTPException

from app import core
from app.services.agent_errors import agent_error
from app.services.agent_image_settings import (
    BACKGROUND_EDIT_FIELDS, SPEC_FIELDS, SPEC_UI_VALUES, image_settings, require_background_format,
)
from app.services.agent_image_specs import agent_image_wire_fields
from app.services.agent_model_catalog import image_spec_candidate_options
from app.services.agent_refs import IMAGE_TYPES
from app.services.canvas_image_refs import ReferenceGraph
from app.services.canvas_image_selection import route_canvas_image, select_canvas_image_model
from firefly_generation import ModelRoutingError, checked_image_models, is_gemini_nb3_native_route

_WIRE_FIELDS = {"quality": "quality", "outputFormat": "output_format"}


def load_spec_providers():
    try:
        return core._app_main().load_api_providers(read_only=True)
    except (HTTPException, OSError, ValueError, TypeError):
        raise agent_error(503, "SERVER_NOT_READY", "无法读取生图服务商配置。",
                          "请在全局设置检查服务商配置后重试。") from None


def _spec_error(field, value, options, *, provider=None, model=None, auto=False, reason=None):
    route = " / ".join(label for label in (provider, model) if label) or "当前设置"
    available = " / ".join(options) or "无"
    hint = ("先指定一个已启用的模型，再选择它实际支持的值。" if auto else
            "按可选值修改，或调用 models.list 后换成支持此规格的服务商和模型。")
    details = {"field": f"runSettings.{field}", "value": value, "options": options}
    if provider:
        details["provider_id"] = provider
    if model:
        details["model"] = model
    problem = reason or "该服务商通道不会发送此参数的所选值，或无法证明会发送"
    return agent_error(400, "INVALID_ARGUMENT", f"{route}：{problem}（{field}={value}）；可选值：{available}。",
                       hint, details=details)


def require_edited_background_format(node, canvas, providers, patch):
    """#723: refuse a write that leaves a background-capable model with a saved transparent background and JPEG.

    `node` is the node as written. The check follows the final settings rather than the edited key, so a model
    switch that wakes a dormant transparency is caught at the write, not later as a run blocker. The canvas only
    marks the pair as a conflict and never writes through here.
    """
    if not BACKGROUND_EDIT_FIELDS & patch.keys():
        return
    try:
        written = core.ProjectImageGenerationRequest(
            **image_settings(node, canvas, providers, core.model_spec_for),
            prompt="image specification", result_node_id="spec-validation", base_revision=0,
        )
    except (HTTPException, ValueError):
        return  # Route and spec checks report a node that cannot form a request.
    require_background_format(written)


def _saved_reference_ids(node, canvas):
    node_id = node.get("id")
    if not node_id:
        return []
    nodes = [item for item in canvas.get("nodes", []) if item.get("id") != node_id]
    graph = ReferenceGraph({**canvas, "nodes": [*nodes, node]}, canvas.get("project_id") or canvas.get("id") or "")
    return [asset for _, asset, _ in graph.image_positions(graph.resolve(node_id))]


def _same_tier(wire, value):
    return isinstance(wire, str) and wire.lower() == value


def validate_spec_patch(node, canvas, providers, patch, *, reference_asset_ids=None, options_for=None):
    """Validate explicit keys, or return the choices for one field without applying a patch."""
    explicit = [options_for] if options_for else [field for field in SPEC_FIELDS if field in patch]
    if not explicit:
        return
    first = explicit[0]
    if node.get("type") not in IMAGE_TYPES:
        if options_for:
            return []
        raise _spec_error(first, patch[first], [], reason="只有可生成图片的节点可以设置此规格")

    # Import lazily: the router and the write path use the same request normalizer.
    from app.routers.api_project_library import project_image_request

    refs = _saved_reference_ids(node, canvas) if reference_asset_ids is None else list(reference_asset_ids)
    settings = node.get("runSettings") or {}
    payloads = {}
    wire_fields = {}

    def request_for(field, value):
        key = field, value
        if key not in payloads:
            effective = {**node, "runSettings": {**settings, **({field: value} if field else {})}}
            try:
                payload = core.ProjectImageGenerationRequest(
                    **image_settings(effective, canvas, providers, core.model_spec_for),
                    prompt="image specification", reference_asset_ids=refs, result_node_id="spec-validation", base_revision=0,
                )
                payloads[key] = payload, project_image_request(payload)
            except (HTTPException, ValueError):
                payloads[key] = None
        return payloads[key]

    def wire_for(model, field, value):
        # An unavailable 8K tier must not count as an alias for an existing raster tier.
        if field == "resolution" and value == "8k" and not is_gemini_nb3_native_route(provider, model):
            return None
        key = model, field, value
        if key not in wire_fields:
            pair = request_for(field, value)
            wire_fields[key] = None
            if pair:
                payload, request = pair
                try:
                    wire_fields[key] = agent_image_wire_fields(
                        provider, model, payload.size, payload.quality,
                        {"width": request.width, "height": request.height, "aspect_ratio": request.aspect_ratio,
                         "resolution": request.resolution, "media_type": request.media_type,
                         "output_format": payload.output_format},
                        has_images=bool(refs),
                    )
                except (HTTPException, ValueError):
                    pass
        return wire_fields[key]

    def sends(model, field, value, request):
        if value not in declared[model][field]:
            return False
        fields = wire_for(model, field, value)
        if not fields:
            return False
        if field in _WIRE_FIELDS:
            return fields.get(_WIRE_FIELDS[field]) == value
        if request.resolution != value:
            return False
        tiers = [fields[key] for key in ("resolution", "image_size", "area") if fields.get(key)]
        if tiers:
            return all(_same_tier(tier, value) for tier in tiers)
        size = fields.get("size")
        if _same_tier(size, value):
            return True
        width, height = core.parse_size_pair(size)
        if min(width, height) <= 0:
            return False
        # GPT Image 2 defines its own tier-to-pixel mapping. Otherwise require
        # the canvas's requested pixels, not an approximate replacement.
        expected = (core.gpt_image_2_request_size(request.size, request.aspect_ratio, request.resolution)
                    if core.is_gpt_image_2_model(model) else request.size)
        if (width, height) != core.parse_size_pair(expected):
            return False
        # A constant/default size, or one shared with another tier, cannot prove the selection.
        other_sizes = []
        for other in SPEC_UI_VALUES["resolution"]:
            if other != value and other != "auto":
                alternative = wire_for(model, "resolution", other) or {}
                dimensions = core.parse_size_pair(alternative.get("size"))
                if min(dimensions) > 0:
                    other_sizes.append(dimensions)
        return bool(other_sizes) and (width, height) not in other_sizes

    def routed_model(payload, request, directory):
        try:
            return route_canvas_image(request, payload, directory, core.route_configured_image_generation).model
        except ModelRoutingError:
            return None

    # The tier and its derived pixels are the values being tested, not a means of
    # eliminating disagreeing automatic candidates before intersecting their options.
    neutral = request_for("resolution", "") if "resolution" in explicit else request_for(None, "")
    if neutral is None:
        if options_for:
            return []
        raise _spec_error(first, patch[first], [], reason="当前节点设置无法构造可验证的生图请求")
    payload, request = neutral
    try:
        provider, _ = select_canvas_image_model(providers, payload.provider_id, payload.model)
    except ModelRoutingError as exc:
        if options_for:
            return []
        raise _spec_error(first, patch[first], [], reason=exc.message) from exc
    models = checked_image_models(provider)
    caps = core.normalize_configured_image_capabilities(provider.get("image_model_capabilities"), models, provider)
    declared = {model: {field: {value.lower() for value in values or ()}
                        for field, values in image_spec_candidate_options(model, caps[model]).items()}
                for model in models}

    auto = payload.routing_mode != "manual"
    pinned = {model: [{**provider, "image_models": [model]}] for model in models}
    if auto:
        unpinned = payload.model_copy(update={"model": ""})
        common = replace(request, size=None, width=None, height=None, resolution=None) if "resolution" in explicit else request
        candidates = [model for model in models if routed_model(unpinned, common, pinned[model])]
    else:
        candidates = []

    for field in explicit:
        options = []
        selected = None
        for value in SPEC_UI_VALUES[field]:
            pair = request_for(field, value)
            if not pair:
                continue
            option_payload, option_request = pair
            actual = routed_model(option_payload, option_request, providers)
            if value == patch.get(field):
                selected = actual
            if actual is None or not sends(actual, field, value, option_request):
                continue
            if auto and (not candidates or not all(
                    routed_model(option_payload.model_copy(update={"model": ""}), option_request, pinned[model])
                    and sends(model, field, value, option_request) for model in candidates)):
                continue
            options.append(value)
        if options_for:
            return options
        if patch[field] not in options:
            raise _spec_error(field, patch[field], options, provider=provider["id"],
                              model=None if auto else (selected or payload.model), auto=auto)
