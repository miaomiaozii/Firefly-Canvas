"""Translate saved canvas settings to the project image task wire format (#396)."""
import math
import re

from PIL import Image

from app.core import checked_effective_image_model, effective_image_provider
from app.services.agent_errors import agent_error
from app.services.agent_node_state import _RATIO_PRESETS, _saved_ratio
from firefly_generation import COMMON_IMAGE_SIZES, GEMINI_FLASH_IMAGE_ASPECT_RATIOS, GEMINI_NATIVE_NB3_8K_SIZES
from firefly_projects import ProjectStoreError

SPEC_UI_VALUES = {
    "resolution": ("auto", "1k", "2k", "4k", "8k"),
    "quality": ("auto", "low", "medium", "high"),
    "outputFormat": ("png", "jpeg", "webp"),
}
SPEC_FIELDS = SPEC_UI_VALUES.keys()

RUN_SETTINGS_PROPERTIES = {
    "model": {"type": "string"},
    "provider_id": {"type": "string"},
    "aspect_ratio": {"type": "string", "description": "宽高比，例如 16:9"},
    "count": {"type": "integer", "minimum": 1, "maximum": 8},
    "routingMode": {"type": "string", "enum": ["auto", "manual"]},
    **{key: {"type": "string", "enum": list(options)} for key, options in SPEC_UI_VALUES.items()},
}
# Tie order follows IMAGE_RATIO_PRESETS, not COMMON_IMAGE_SIZES pixel order.
_RATIOS = ("1:1", "2:3", "3:2", "3:4", "4:3", "4:5", "5:4", "9:16", "16:9", "21:9", "9:21", "1:4", "4:1", "1:8", "8:1")
_RATIO_KEY = {value: key for key, value in _RATIO_PRESETS.items()}
_SIZE_RATIOS = [*GEMINI_FLASH_IMAGE_ASPECT_RATIOS[:5], "9:16", "16:9", "21:9", "9:21", "4:5", "5:4", "1:4", "4:1", "1:8", "8:1"]


def invalid(message):
    return agent_error(400, "INVALID_ARGUMENT", message, "请检查节点的生图参数后重试。")


def validate_patch(value):
    if not isinstance(value, dict) or value.keys() - RUN_SETTINGS_PROPERTIES.keys():
        raise invalid("runSettings must be an object containing only " + ", ".join(RUN_SETTINGS_PROPERTIES))
    for key, item in value.items():
        if key == "count":
            if type(item) is not int or not 1 <= item <= 8:
                raise invalid("runSettings.count must be an integer from 1 to 8")
        elif key in SPEC_UI_VALUES and item not in SPEC_UI_VALUES[key]:
            values = list(SPEC_UI_VALUES[key])
            raise agent_error(400, "INVALID_ARGUMENT", f"runSettings.{key} must use an exact canvas value",
                              "按原样填写画布字段的取值，不要使用自定义规格。",
                              details={"field": f"runSettings.{key}", "ui_values": values})
        elif not isinstance(item, str) or len(item) > 200:
            raise invalid(f"runSettings.{key} must be a string of at most 200 characters")
        elif key == "routingMode" and item not in ("auto", "manual"):
            raise invalid("runSettings.routingMode must be auto or manual")
        elif key == "aspect_ratio" and not _saved_ratio(item):
            raise invalid("runSettings.aspect_ratio must be a positive width:height ratio")
    # #555: Infer intent before composing preview edits; an earlier explicit mode is not part of this edit.
    if "model" in value and "routingMode" not in value:
        return {**value, "routingMode": "manual"}
    return value


def saved_ratio(settings):
    key = settings.get("ratio")
    if key in ("custom", "source"):
        return _saved_ratio(settings.get("customRatio"))
    return (_RATIO_PRESETS.get(key) if isinstance(key, str) else None) or _saved_ratio(settings.get("aspect_ratio"))


def merge_patch(settings, patch):
    prev = {key: settings.get(key) if key != "aspect_ratio" else saved_ratio(settings) for key in patch}
    merged = {**settings, **{key: value for key, value in patch.items() if key != "aspect_ratio"}}
    if "aspect_ratio" in patch and prev["aspect_ratio"] != patch["aspect_ratio"]:
        ratio = patch["aspect_ratio"].strip()
        # The composer writes `ratio`, so don't leave a stale alias that could win on a later browser edit.
        merged.pop("aspect_ratio", None)
        merged["ratio"] = _RATIO_KEY.get(ratio, "custom")
        if merged["ratio"] == "custom":
            merged["customRatio"] = ratio
    return merged, prev


def _count(value):
    if value is None or value is False or value == "":
        return 1
    try:
        number = float(value)
        if not math.isfinite(number) or not float(max(1, min(8, number))).is_integer():
            raise ValueError
        return max(1, min(8, int(number)))
    except (ValueError, TypeError, OverflowError) as exc:
        raise invalid("Saved runSettings.count does not resolve to an image count") from exc


def _ratio_log(ratio):
    a, b = map(float, ratio.split(":"))
    return math.log(a) - math.log(b)


def nearest_aspect_ratio(ratio, allowed):
    if not allowed or ratio in allowed:
        return ratio
    candidates = [item for item in _RATIOS if item in allowed]
    current = _ratio_log(ratio)
    def score(item):
        target = _ratio_log(item)
        return abs(target - current) + (math.log(2) if target and target * current < 0 else 0)
    return min(candidates, key=score) if candidates else ratio


def _nearest_enumerated_aspect_ratio(ratio, options):
    if not options or ratio in options:
        return ratio
    target = _ratio_log(ratio)
    best, distance = ratio, math.inf
    for option in options:
        score = abs(_ratio_log(option) - target)
        # Match the canvas tolerance so log rounding cannot reorder mathematical ties.
        if distance == math.inf or distance - score > 4 * math.ulp(1.0) * max(1, distance, score):
            best, distance = option, score
    return best


def _owned_source_ratio(node, canvas):
    project_id = canvas.get("project_id")
    if not project_id or not node.get("images"):
        return None
    from app.core import _app_main

    store = _app_main().FIREFLY_PROJECT_STORE
    # Browser image selection is transient; use the first readable owned image on the saved node.
    # Replacements may leave stale node dimensions, so open only the current asset's local header.
    for item in node["images"]:
        asset_id = item.get("asset_id") if isinstance(item, dict) else None
        if not isinstance(asset_id, str) or not asset_id:
            continue
        try:
            source, = store.image_tool_sources(project_id, [asset_id])
            with Image.open(source[1]) as image:
                width, height = image.size
                # PNG's getexif override can decode the entire raster to look for late metadata.
                if Image.Image.getexif(image).get(274) in (5, 6, 7, 8):
                    width, height = height, width
            if min(width, height) > 0:
                divisor = math.gcd(width, height)
                return f"{width // divisor}:{height // divisor}"
        except (ProjectStoreError, OSError, ValueError, SyntaxError, Image.DecompressionBombError):
            continue
    return None


def size_for_ratio(ratio, key, resolution, settings):
    if resolution == "custom":
        return str(settings.get("customSize") or "").strip() or "1024x1024"
    if key in ("custom", "source") and ratio:
        log_ratio = _ratio_log(ratio)
        # Clamp the calculation, not the requested aspect_ratio; avoid numeric overflow at extreme input ratios.
        scale = math.exp(max(-100, min(100, log_ratio)))
        long_side = {"1k": 1536, "2k": 2048, "4k": 3840}.get(resolution, 1024)
        limit = {"1k": 1572864, "2k": 4194304, "4k": 8294400}.get(resolution, long_side**2)
        w = long_side if scale >= 1 else min(long_side * scale, math.sqrt(limit * scale))
        h = long_side if scale <= 1 else min(long_side / scale, math.sqrt(limit / scale))
        return f"{max(64, int(w / 16) * 16)}x{max(64, int(h / 16) * 16)}"
    return COMMON_IMAGE_SIZES.get(resolution, COMMON_IMAGE_SIZES["1k"])[_SIZE_RATIOS.index(ratio) if ratio in _SIZE_RATIOS else 0]


def model_size_for_ratio(capabilities, ratio, key, resolution, settings):
    # #680：带固定尺寸表的模型只能查表，查不到返回空串，不退回通用换算。
    table = (capabilities or {}).get("size_table")
    if table:
        return table.get(resolution, {}).get(ratio, "")
    if resolution == "8k":
        # Only model routing admits this explicit tier; these pixels are nominal geometry, not a wire size.
        return GEMINI_NATIVE_NB3_8K_SIZES[_SIZE_RATIOS.index(ratio)] if ratio in _SIZE_RATIOS else ""
    return size_for_ratio(ratio, key, resolution, settings)


def node_image_provider_id(node):
    # Canvas defaults can supply parameters, but cannot bind a node to a provider.
    settings = node.get('runSettings')
    return str(settings.get('provider_id') or '').strip() if isinstance(settings, dict) else ''


def allowed_aspect_ratios(provider, model, model_spec_for):
    capabilities = (provider.get('image_model_capabilities') or {}).get(model)
    return (capabilities or {}).get('aspect_ratios') or (
        (model_spec_for(model) or {}).get('parameters', {}).get('aspect_ratio', {}).get('options'))


BACKGROUND_SETTING = "runSettings.imageBackground"
_BACKGROUND_WIRE_SETTINGS = {"background": BACKGROUND_SETTING, "output_format": "runSettings.outputFormat"}
# #723: an edit touching any of these is judged on the settings it leaves behind. Other edits are not, so an older
# conflict never blocks an unrelated change such as a prompt.
BACKGROUND_EDIT_FIELDS = frozenset({"provider_id", "model", "outputFormat", "imageBackground"})


def _saved_background(settings, capabilities, model_spec_for):
    # #712 Q2: same rule as the canvas apiImageBackground. Only a model whose spec declares background offers the
    # choice; elsewhere the canvas hides it and never sends it, so a stale saved value is not part of the request.
    spec_model = (capabilities or {}).get("spec_model")
    param = ((model_spec_for(spec_model) or {}).get("parameters") or {}).get("background") if spec_model else None
    if not isinstance(param, dict) or not isinstance(param.get("options"), list):
        return ""
    value = str(settings.get("imageBackground") or "")
    value = value if value in param["options"] else str(param.get("default") or "")
    # The opaque default is never sent, so opaque Agent requests stay identical to pre-#703 ones.
    return "transparent" if value == "transparent" else ""


def names_background(exc):
    details = exc.detail.get("details") if isinstance(exc.detail, dict) else None
    return isinstance(details, dict) and BACKGROUND_SETTING in (details.get("field"), *(details.get("fields") or ()))


def require_background_format(payload):
    """ADR 0006: JPEG cannot carry alpha and the user picks the replacement format, so refuse and name both settings."""
    from fastapi import HTTPException

    from app.services import soon_runware

    try:
        soon_runware.runware_nb3_transparent(payload.background, payload.output_format)
    except HTTPException as exc:
        fields = [_BACKGROUND_WIRE_SETTINGS[name] for name in exc.detail["incompatible_parameters"]]
        raise agent_error(400, "INVALID_ARGUMENT", f"{' and '.join(fields)} conflict: {exc.detail['message']}",
                          exc.detail["message"], details={"fields": fields}) from exc


def require_background_route(payload, provider, model):
    """#712 Q2 / ADR 0006: automatic routing, a fallback or a retry may only land where the transparent background
    still applies; stop and name the setting rather than generate an opaque image. #723: one code for this cause on
    every path; an invalid parameter value stays INVALID_ARGUMENT."""
    from app.services import soon_runware

    if payload.background != "transparent" or (provider and soon_runware.runware_nb3_matches(provider, model)):
        return
    raise agent_error(400, "BACKGROUND_UNSUPPORTED", f"{BACKGROUND_SETTING}=transparent is not supported by model {model}",
                      f"透明背景（{BACKGROUND_SETTING}）只支持 Runware 通道的 Nano Banana 3，{model} 不支持；"
                      "不会去掉透明再生成。请换回该模型，或在画布里把背景改回默认。",
                      details={"field": BACKGROUND_SETTING, "value": "transparent", "model": model})


def image_settings(node, canvas, providers, model_spec_for):
    node_settings = node.get("runSettings")
    defaults = canvas.get("settings")
    settings = {**(defaults if isinstance(defaults, dict) else {}),
                **(node_settings if isinstance(node_settings, dict) else {})}
    if isinstance(node_settings, dict) and "aspect_ratio" in node_settings and "ratio" not in node_settings:
        settings.pop("ratio", None)
    from app.services.canvas_image_refs import outpaint_geometry

    outpaint = outpaint_geometry(node)
    if (settings.get("apiKind") == "video" and not outpaint) or settings.get("engine", "api") not in ("", "api"):
        raise invalid("Use browser generation for non-image-API settings")
    if not settings and not outpaint:
        return dict(size=str(node.get("generation_size") or "1024x1024"), width=node.get("width"),
                    height=node.get("height"), aspect_ratio=str(node.get("aspect_ratio") or "1:1"),
                    resolution=str(node.get("generation_resolution") or "1k"))
    provider_id = node_image_provider_id(node)
    model = str(settings.get("model") or "").strip() if provider_id else ""
    provider = effective_image_provider(next((p for p in providers if p.get("id") == provider_id.lower()), {}))
    parameter_model = checked_effective_image_model(provider, model)
    capabilities = (provider.get("image_model_capabilities") or {}).get(parameter_model)
    ratio = outpaint or saved_ratio(settings)
    key = "custom" if outpaint else settings.get("ratio")
    if not outpaint and (capabilities or {}).get("aspect_ratio_mode") == "enumerated":
        if key == "source":
            ratio = _owned_source_ratio(node, canvas)
        ratio = _nearest_enumerated_aspect_ratio(ratio or _saved_ratio(key) or "1:1", capabilities.get("aspect_ratios"))
        if key not in ("custom", "source"):
            key = _RATIO_KEY.get(ratio, "custom")
    elif key not in ("custom", "source"):
        allowed = allowed_aspect_ratios(provider, parameter_model, model_spec_for)
        ratio = nearest_aspect_ratio(ratio, allowed) if ratio in _RATIOS else ratio or "1:1"
        key = _RATIO_KEY.get(ratio, "custom")
    explicit = capabilities is None or capabilities.get("arbitrary_resolution") is True or bool(capabilities.get("resolutions"))
    compact_model = re.sub(r"[^a-z0-9]", "", parameter_model.lower())
    default_resolution = "4k" if compact_model.startswith("gptimage2") or compact_model.endswith("gptimage2") else "1k"
    resolution = str(settings.get("resolution") or "")
    size = (model_size_for_ratio(capabilities, ratio, key, resolution or default_resolution, settings)
            if explicit and not outpaint else "")
    if explicit and not outpaint and (resolution == "auto" or not re.fullmatch(r"\d+\s*[xX*]\s*\d+", size)):
        raise invalid("Saved image size cannot be submitted as a project image task")
    if not ratio and key in ("custom", "source") and size:
        w, h = map(int, re.split(r"[xX*]", size))
        if min(w, h) > 0:
            divisor = math.gcd(w, h)
            ratio = f"{w // divisor}:{h // divisor}"
    manual = settings.get("routingMode") == "manual"
    return dict(size=size, aspect_ratio=ratio or "", resolution=resolution if explicit else "",
                n=_count(settings.get("count")), routing_mode="manual" if manual else "auto",
                provider_id=provider_id, model=model,
                quality=str(settings.get("quality") or "auto"), output_format=str(settings.get("outputFormat") or ""),
                background=_saved_background(settings, capabilities, model_spec_for),
                angle_preset=str(settings.get("anglePreset") or "none"))
