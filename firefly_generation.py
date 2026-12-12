"""Unified, parameter-preserving routing for online media generation.

Routing selects an execution target and explains incompatibilities without
consulting an upstream API. Adapters translate the approved request.
This module deliberately has no HTTP, filesystem, or FastAPI dependencies.
"""

from __future__ import annotations

import copy
import math
import re
import urllib.parse
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping, Sequence


ANGLE_PROMPT_PRESETS = {
    "none": "",
    "front": "正面视角",
    "front-three-quarter": "前侧四分之三视角",
    "side": "正侧面视角",
    "rear-three-quarter": "后侧四分之三视角",
    "rear": "背面视角",
    "top": "俯视角度",
    "low": "低机位仰视角度",
}

CLI_PROTOCOLS = {"codex", "gemini-cli"}
# #236 即梦整体剔除：CLI 视频链路随之清零（原唯一成员 jimeng），在线视频协议不受影响。
VIDEO_CLI_PROTOCOLS = set()
VIDEO_EXECUTION_PROTOCOLS = {"openai", "apimart", "volcengine", "runninghub"} | VIDEO_CLI_PROTOCOLS
# #330: MiniMax 的请求/响应形状是协议内生的（H3 images），不允许 model_protocols 逐模型改协议。
# #331: 本地 ComfyUI 是工作流图接口，同理不允许被改成 REST 协议。
FIXED_PROTOCOL_PROVIDER_IDS = {"modelscope", "volcengine", "runninghub", "comfyui", "minimax"}
# 服务商文档（gpt-best.apifox.cn api-341817446 / api-420361512）：nano-banana 与
# nano-banana-pro（gemini-3-pro-image-preview）的基础宽高比。
# 21:9 与其镜像 9:21 一起支持（服务商档位 1280x544 / 544x1280 成对存在）。
GEMINI_ASPECT_RATIOS = ["1:1", "2:3", "3:2", "3:4", "4:3", "4:5", "5:4", "9:16", "16:9", "21:9", "9:21"]
# 服务商文档（api-420646217 / api-481108294 / api-512112774 / api-512273870）：
# Nano Banana 2 家族（gemini-3.1-flash-image-preview[-lite]、nano-banana-2*、
# gemini-nano-banana-2.1*）额外支持极端比例 1:4 / 4:1 / 8:1 / 1:8，共 15 种。
# #695：gemini-nano-banana-3 按用户裁定与 3.1-flash 用同一组；soon 文档只列 14 种（无 9:21）。
GEMINI_FLASH_IMAGE_ASPECT_RATIOS = [*GEMINI_ASPECT_RATIOS, "1:4", "4:1", "8:1", "1:8"]
# soon 原生 Nano Banana 3（#695）。参考图上限来自 https://soonstudio.ai/model/google/gemini-nano-banana-3 。
GEMINI_NATIVE_NB3_MODEL = "gemini-nano-banana-3"
NANO_BANANA_3_MODEL = re.compile(r"gemini-nano-banana-3(?:-(?:1k|2k|4k))?")
NANO_BANANA_3_MAX_REFERENCE_IMAGES = 14
# gpt-image 家族（gpt-image-2 / -all / 2.5-flare / 2.5-sunburst / gpt-image-1.5 /
# gpt-4o-image）不吃 aspect_ratio，只接受 size，且服务商硬约束长宽比 ≤3:1
# （api-447258891 / api-515692647 / api-515693868）。所以极端比例 1:4 / 4:1 /
# 8:1 / 1:8 对 gpt 家族不可用，可用集就是 11 种基础比例。
GPT_IMAGE_ASPECT_RATIOS = list(GEMINI_ASPECT_RATIOS)
# 每种比例的像素档位（前端 SIZE_MAP 必须与此逐一对应，见 docs/api-parameter-rules.md）。
# 服务商在收到 aspect_ratio 时不写 size，档位只用于画布几何与能力校验。
COMMON_IMAGE_SIZES = {
    "1k": [
        "1024x1024", "1024x1536", "1536x1024", "1008x1344", "1344x1008", "720x1280", "1280x720", "1280x544", "544x1280",
        "1152x1440", "1440x1152", "384x1536", "1536x384", "192x1536", "1536x192",
    ],
    "2k": [
        "2048x2048", "1360x2048", "2048x1360", "1536x2048", "2048x1536", "1152x2048", "2048x1152", "2048x880", "880x2048",
        "1600x2000", "2000x1600", "512x2048", "2048x512", "256x2048", "2048x256",
    ],
    "4k": [
        "4096x4096", "2352x3520", "3520x2352", "2448x3264", "3264x2448", "2160x3840", "3840x2160", "3840x1648", "1648x3840",
        "3072x3840", "3840x3072", "960x3840", "3840x960", "480x3840", "3840x480",
    ],
}
# Nominal canvas geometry only; the native wire sends a ratio and tier (ADR 0006).
GEMINI_NATIVE_NB3_8K_SIZES = tuple(
    "x".join(str(2 * int(axis)) for axis in size.split("x")) for size in COMMON_IMAGE_SIZES["4k"]
)
ROUTED_PARAMETER_NAMES = (
    "media_type",
    "size",
    "width",
    "height",
    "aspect_ratio",
    "resolution",
    "duration",
    "quality",
    "reference_count",
    "image_reference_count",
    "video_reference_count",
    "audio_reference_count",
    "audio_reference",
    "seed",
    "enhance_prompt",
    "enable_upsample",
    "watermark",
    "camera_fixed",
    "return_last_frame",
    "generate_audio",
    "protocol",
    "base_url",
    "api_key",
    "adapter_schema",
    "reference_size",
)


def _effective_protocol(provider: Mapping[str, Any], model: str) -> str:
    base = str(provider.get("protocol") or "openai").strip().lower()
    provider_id = str(provider.get("id") or "").strip().lower()
    if provider_id in FIXED_PROTOCOL_PROVIDER_IDS:
        return base
    overrides = provider.get("model_protocols") if isinstance(provider.get("model_protocols"), Mapping) else {}
    return str(overrides.get(model) or base).strip().lower()


@dataclass(frozen=True)
class ImageGenerationRequest:
    prompt: str
    size: str
    width: int | None
    height: int | None
    aspect_ratio: str
    resolution: str
    reference_asset_ids: tuple[str, ...] = ()
    media_type: str = "image"
    quality: str = "auto"
    count: int = 1

    def __post_init__(self) -> None:
        object.__setattr__(self, "reference_asset_ids", tuple(self.reference_asset_ids or ()))

    def to_dict(self) -> dict[str, Any]:
        return {
            "prompt": self.prompt,
            "size": self.size,
            "width": self.width,
            "height": self.height,
            "aspect_ratio": self.aspect_ratio,
            "resolution": self.resolution,
            "reference_asset_ids": list(self.reference_asset_ids),
            "reference_count": len(self.reference_asset_ids),
            "media_type": self.media_type,
            "quality": self.quality,
            "count": self.count,
        }


@dataclass(frozen=True)
class VideoGenerationRequest:
    """An immutable, user-authored online-video request for capability routing."""

    prompt: str
    size: str
    width: int | None
    height: int | None
    aspect_ratio: str
    resolution: str
    duration: int
    image_reference_asset_ids: tuple[str, ...] = ()
    video_reference_asset_ids: tuple[str, ...] = ()
    audio_reference_asset_ids: tuple[str, ...] = ()
    media_type: str = "video"
    quality: str = "auto"
    count: int = 1
    seed: int | None = None
    enhance_prompt: bool = False
    enable_upsample: bool = False
    watermark: bool = False
    camera_fixed: bool = False
    return_last_frame: bool = False
    generate_audio: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "image_reference_asset_ids", tuple(self.image_reference_asset_ids or ()))
        object.__setattr__(self, "video_reference_asset_ids", tuple(self.video_reference_asset_ids or ()))
        object.__setattr__(self, "audio_reference_asset_ids", tuple(self.audio_reference_asset_ids or ()))

    def to_dict(self) -> dict[str, Any]:
        image_ids = list(self.image_reference_asset_ids)
        video_ids = list(self.video_reference_asset_ids)
        audio_ids = list(self.audio_reference_asset_ids)
        return {
            "prompt": self.prompt,
            "size": self.size,
            "width": self.width,
            "height": self.height,
            "aspect_ratio": self.aspect_ratio,
            "resolution": self.resolution,
            "duration": self.duration,
            "image_reference_asset_ids": image_ids,
            "video_reference_asset_ids": video_ids,
            "audio_reference_asset_ids": audio_ids,
            "image_reference_count": len(image_ids),
            "video_reference_count": len(video_ids),
            "audio_reference_count": len(audio_ids),
            "reference_count": len(image_ids) + len(video_ids) + len(audio_ids),
            "media_type": self.media_type,
            "quality": self.quality,
            "count": self.count,
            "seed": self.seed,
            "enhance_prompt": self.enhance_prompt,
            "enable_upsample": self.enable_upsample,
            "watermark": self.watermark,
            "camera_fixed": self.camera_fixed,
            "return_last_frame": self.return_last_frame,
            "generate_audio": self.generate_audio,
        }


@dataclass(frozen=True)
class GenerationRoute:
    provider_id: str
    provider_name: str
    model: str
    protocol: str
    adapter: str
    reason: str
    request: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider_id": self.provider_id,
            "provider_name": self.provider_name,
            "model": self.model,
            "protocol": self.protocol,
            "adapter": self.adapter,
            "reason": self.reason,
            "request": copy.deepcopy(self.request),
        }


# Backward-compatible name for persisted image-route callers.
ImageGenerationRoute = GenerationRoute


class ModelRoutingError(ValueError):
    def __init__(
        self,
        message: str,
        *,
        incompatible_parameters: Iterable[str] = (),
        code: str = "no_compatible_image_model",
    ) -> None:
        self.code = code
        self.message = message
        incompatible = set(incompatible_parameters)
        ordered = [name for name in ROUTED_PARAMETER_NAMES if name in incompatible]
        self.incompatible_parameters = ordered
        suffix = f"（不兼容参数：{', '.join(ordered)}）" if ordered else ""
        super().__init__(message + suffix)

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": str(self),
            "incompatible_parameters": list(self.incompatible_parameters),
        }


def apply_angle_preset(prompt: str, preset: str) -> str:
    original = str(prompt or "").strip()
    key = str(preset or "none").strip().lower()
    instruction = ANGLE_PROMPT_PRESETS.get(key)
    if instruction is None:
        raise ValueError(f"未知角度参考预设：{preset}")
    if not instruction:
        return original
    return f"{original}\n\n角度参考：{instruction}。" if original else f"角度参考：{instruction}。"


def is_soon_provider(provider: Mapping[str, Any] | None) -> bool:
    host = urllib.parse.urlsplit(str((provider or {}).get("base_url") or "").strip()).hostname or ""
    return host == "soonstudio.ai" or host.endswith(".soonstudio.ai")


# soon 的 nano-banana-pro 走 /v1/images/generations 无论 size/resolution 都只出 1264x848；
# 它就是 Gemini 3 Pro Image，同一服务商的原生 gemini-3-pro-image 实测 imageSize=4K 出 4096x4096
# （2026-11-19）。所以后台换成原生模型发出，节点上仍显示用户选的名字。
SOON_GEMINI_NATIVE_ALIASES = {"nano-banana-pro": "gemini-3-pro-image"}


def soon_gemini_native_model(provider: Mapping[str, Any] | None, model: str) -> str:
    """返回实际发给 soon 原生接口的模型名；非 soon 或无别名时原样返回。"""
    if not is_soon_provider(provider):
        return model
    return SOON_GEMINI_NATIVE_ALIASES.get(str(model or "").strip().lower(), model)


def is_soon_gemini_native_image_model(provider: Mapping[str, Any] | None, model: str) -> bool:
    """soon 的 Gemini 图像模型只认原生 generateContent。

    /v1/images/generations 会回 400 gemini_native_request_required（日志 2026-11-19）；
    gemini-nano-banana-2.1 走 images 端点则是异步任务且实测失败退款，原生同步出图正常。
    """
    if not is_soon_provider(provider):
        return False
    value = str(soon_gemini_native_model(provider, model) or "").strip().lower()
    return value.startswith("gemini-") and ("image" in value or "nano-banana" in value)


def is_gemini_nb3_native_route(provider: Mapping[str, Any] | None, model: str) -> bool:
    if str(model or "").strip().casefold() != GEMINI_NATIVE_NB3_MODEL or not provider:
        return False
    protocol = _effective_protocol(provider, model)
    if protocol == "gemini":
        return True
    overrides = provider.get("model_protocols")
    explicit = overrides.get(model) if isinstance(overrides, Mapping) else None
    return (protocol == "openai" and str(explicit or "").strip().lower() != "openai"
            and is_soon_gemini_native_image_model(provider, model))


def _is_standard_soon_image_target(provider: Mapping[str, Any]) -> bool:
    if provider.get("image_generation_endpoint") or provider.get("image_edit_endpoint"):
        return False
    try:
        url = urllib.parse.urlsplit(str(provider.get("base_url") or "").strip().rstrip("/"))
        port = url.port
    except ValueError:
        return False
    return (url.scheme == "https" and url.hostname == "api.soonstudio.ai" and port in (None, 443)
            and url.path in ("", "/v1") and "@" not in url.netloc and not url.query and not url.fragment)


def is_soon_native_layer_split_route(provider: Mapping[str, Any] | None, model: str) -> bool:
    # #721 依赖 soon 客户端任务号取回，其他 Gemini 兼容站点即使能发 generateContent 也不能承诺交付。
    if not provider or str(provider.get("id") or "").strip().lower() in FIXED_PROTOCOL_PROVIDER_IDS:
        return False
    return _is_standard_soon_image_target(provider) and is_gemini_nb3_native_route(provider, model)


# #680：soon 上架自有 Nano Banana 3 前的过渡通道，只服务这一个模型，届时整块删除。
SOON_RUNWARE_NB3_MODEL = "runware/google-gemini-nano-banana-3"


def is_soon_runware_nb3_route(provider: Mapping[str, Any] | None, model: str) -> bool:
    """只认 soon 官方域名上的这一个模型；自定义端点或协议覆盖保持原路由 (#680)。"""
    provider = provider or {}
    model = str(model or "").strip()
    if model.casefold() != SOON_RUNWARE_NB3_MODEL or not _is_standard_soon_image_target(provider):
        return False
    modes = provider.get("model_request_modes")
    mode = modes.get(model) if isinstance(modes, Mapping) else None
    return (_effective_protocol(provider, model) == "openai"
            and str(mode or provider.get("image_request_mode") or "openai").strip().lower() == "openai")


def soon_matting_mode(provider: Mapping[str, Any] | None, model: str) -> str:
    # #681：抠图的透明和取回能力取决于实际线路，不能由已保存的能力声明开启。
    if is_soon_runware_nb3_route(provider, model):
        return "single"
    if is_soon_native_layer_split_route(provider, model):
        return "multi"
    return ""


def requested_image_action(parameters: Mapping[str, Any] | None) -> str:
    # 路由和重试预算在正式校验前就要识别付费动作；分层 SVG 的参数就是空字典，不能按真值判断。
    if not isinstance(parameters, Mapping):
        return ""
    return next((key for key in ("layer_split", "matting", "upscale", "svg_layering") if parameters.get(key) is not None), "")


def is_soon_openrouter_video_model(provider: Mapping[str, Any] | None, model: str) -> bool:
    # soon 的 openrouter/* 视频模型只在 openrouter 渠道分组可用（默认分组回 model_group_unavailable），
    # 走 /openrouter/v1/videos，格式同 OpenRouter 视频 API。
    return is_soon_provider(provider) and str(model or "").strip().lower().startswith("openrouter/")


def _soon_gemini_native_capabilities(model: str) -> dict[str, Any]:
    # 用原生 imageConfig.imageSize 而非 -2k/-4k 变体模型名：soon 的 /v1/models 不提供这些变体。
    # 1K/2K/4K 是共用档；8K 只由通过原生 NB3 路由校验的调用者补入。
    identifier = str(model or "").strip().lower()
    capability: dict[str, Any] = {
        "aspect_ratios": _banana_aspect_ratios(identifier),
        "resolutions": ["1k", "2k", "4k"],
        "sizes": [size for values in COMMON_IMAGE_SIZES.values() for size in values],
    }
    if NANO_BANANA_3_MODEL.fullmatch(identifier):
        # 上架当天添加的配置存的是「未知模型」推断（任意尺寸、20 张参考图），不是用户声明。
        capability.update({
            "max_reference_images": NANO_BANANA_3_MAX_REFERENCE_IMAGES,
            "arbitrary_size": False,
            "arbitrary_aspect_ratio": False,
            "arbitrary_resolution": False,
        })
    return capability


def _numeric_image_bound(value: Any, *, allow_zero: bool = False) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        number = float(value)
    except (ValueError, OverflowError):
        return None
    return number if math.isfinite(number) and (number >= 0 if allow_zero else number > 0) else None


def _bounded_image_options(options: Iterable[str], raw: Mapping[str, Any], key: str, arbitrary: str) -> list[str]:
    declared = _string_list(raw.get(key))
    allowed = {value.casefold() for value in declared}
    # A wildcard is not a narrower provider restriction. An explicit empty list is.
    return [value for value in options if key not in raw or raw.get(arbitrary) or "*" in allowed or value.casefold() in allowed]


def _bounded_image_capability(canonical: str, spec: Mapping[str, Any], raw: Mapping[str, Any], *, legacy_minimax: bool) -> dict[str, Any]:
    limits = spec["limits"]
    parameters = spec.get("parameters") or {}
    bounds: dict[str, Any] = {
        "spec_model": canonical,
        "arbitrary_size": False,
        "arbitrary_aspect_ratio": False,
        "arbitrary_resolution": False,
        "custom_size": limits.get("custom_size", True) and raw.get("custom_size") is not False,
    }
    for key in ("min_pixels", "max_pixels", "max_ratio", "max_reference_images"):
        allow_zero = key == "max_reference_images"
        declared = _numeric_image_bound(raw.get(key), allow_zero=allow_zero)
        if key == "max_ratio" and declared is not None and declared < 1:
            declared = None
        limit = limits[key]
        effective = (max if key == "min_pixels" else min)(limit, declared) if declared is not None else limit
        bounds[key] = effective if key == "max_ratio" else math.ceil(effective) if key == "min_pixels" else int(effective)

    presets = parameters.get("aspect_ratio", {}).get("options") or GEMINI_FLASH_IMAGE_ASPECT_RATIOS
    declared_ratios = set(_string_list(raw.get("aspect_ratios")))
    # Native MiniMax's old saved list was only a set of UI presets, not a cap
    # on source ratios. A genuinely narrower declaration still takes precedence.
    continuous = (
        "aspect_ratios" not in raw or "*" in declared_ratios or bool(raw.get("arbitrary_aspect_ratio"))
        or (raw.get("spec_model") == canonical and raw.get("aspect_ratio_mode") == "bounded")
        or (legacy_minimax and spec.get("api_type") == "minimax_images" and declared_ratios == set(presets))
    )
    bounds["aspect_ratio_mode"] = "bounded" if continuous else "enumerated"
    native_ratio = limits["max_ratio"]
    candidates = [*presets, f"1:{native_ratio}", f"{native_ratio}:1"] if continuous else sorted(declared_ratios)
    bounds["aspect_ratios"] = [
        ratio for ratio in dict.fromkeys(candidates) if _image_ratio_within_bound(ratio, bounds["max_ratio"])
    ]
    tiers = [tier.lower() for tier in parameters["resolution"]["options"]]
    bounds["resolutions"] = _bounded_image_options(tiers, raw, "resolutions", "arbitrary_resolution")
    sizes = _string_list(raw.get("sizes"))
    if "sizes" in raw and "*" not in sizes and not raw.get("arbitrary_size"):
        bounds["sizes"] = sizes
    return bounds


def _soon_runware_nb3_capability(spec: Mapping[str, Any], raw: Mapping[str, Any]) -> dict[str, Any]:
    # 宽高是 schema 的固定枚举：只给有表项的比例和档位，服务商记录只能收窄 (#680)。
    capability = _bounded_image_capability(SOON_RUNWARE_NB3_MODEL, spec, raw, legacy_minimax=False)
    capability["aspect_ratio_mode"] = "enumerated"
    capability["aspect_ratios"] = _bounded_image_options(
        spec["parameters"]["aspect_ratio"]["options"], raw, "aspect_ratios", "arbitrary_aspect_ratio")
    capability["size_table"] = {tier: dict(spec["size_table"][tier]) for tier in capability["resolutions"]}
    return capability


def _image_ratio_within_bound(value: str, max_ratio: float) -> bool:
    pair = re.fullmatch(r"\s*([0-9]{1,6})\s*:\s*([0-9]{1,6})\s*", value)
    if not pair:
        return False
    width, height = map(int, pair.groups())
    return min(width, height) > 0 and max(width, height) <= max_ratio * min(width, height)


def match_bounded_image_model_spec(
    model: str, specs: Mapping[str, Mapping[str, Any]], *, soon: bool = False,
) -> tuple[str, Mapping[str, Any]] | None:
    identifier = str(model or "").strip().casefold().rsplit("/", 1)[-1]
    # Dated aliases may overlap a shorter family. A suffix still needs a token boundary.
    matches = ((len(name), canonical, spec) for canonical, spec in specs.items() if spec.get("bounded_image_family")
               for name in (canonical, *spec.get("model_aliases", ()), *(spec.get("soon_model_aliases", ()) if soon else ()))
               if re.match(rf'{re.escape(name.casefold())}(?:$|[-_:])', identifier))
    match = max(matches, key=lambda item: item[0], default=None)
    return (match[1], match[2]) if match else None


def match_seedream_image_spec(
    model: str, specs: Mapping[str, Mapping[str, Any]],
) -> tuple[str, Mapping[str, Any]] | None:
    bounded = match_bounded_image_model_spec(model, specs, soon=True)
    return bounded if bounded and bounded[0].startswith('seedream-v') else None


def is_comfly_image_provider(provider: Mapping[str, Any] | None, default_base_url: str = '') -> bool:
    provider = provider or {}
    return ('comfly' in str(provider.get('base_url') or default_base_url or '').strip().lower()
            or 'comfly' in str(provider.get('id') or '').strip().lower())


def soon_image_size_alignment(provider: Mapping[str, Any] | None, model: str, spec: Mapping[str, Any]) -> int | None:
    alignment = spec.get("soon_size_multiple")
    if not alignment or not provider or not is_soon_provider(provider):
        return None
    protocols = provider.get("model_protocols")
    modes = provider.get("model_request_modes")
    protocol = protocols.get(model) if isinstance(protocols, Mapping) else None
    mode = modes.get(model) if isinstance(modes, Mapping) else None
    if str(protocol or provider.get("protocol") or "openai").strip().lower() != "openai":
        return None
    if str(mode or provider.get("image_request_mode") or "openai").strip().lower() not in {"openai", "openai-json"}:
        return None
    return alignment


def normalize_image_model_capabilities(
    value: Any,
    models: Sequence[str],
    provider: Mapping[str, Any] | None = None,
    *,
    bounded_image_specs: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    """Return sanitized online-image capabilities, using the caller's family specs."""
    source = value if isinstance(value, Mapping) else {}
    result: dict[str, dict[str, Any]] = {}
    provider = provider or {}
    soon = is_soon_provider(provider)
    protocol = str(provider.get('protocol') or 'openai').strip().lower()
    ark = protocol == 'volcengine'
    comfly = is_comfly_image_provider(provider)
    modes = provider.get('model_request_modes')
    specs = bounded_image_specs or {}
    for model in models:
        bounded = match_bounded_image_model_spec(model, specs, soon=soon)
        alignment = soon_image_size_alignment(provider, model, bounded[1]) if bounded else None
        if bounded and soon and not alignment:
            bounded = match_bounded_image_model_spec(model, specs)
        if bounded and bounded[1].get('soon_only') and not alignment:
            bounded = None
        seedream = match_seedream_image_spec(model, specs) if ark or comfly else None
        model_mode = modes.get(model) if isinstance(modes, Mapping) else None
        comfly_seedream = (comfly and seedream and seedream[0] == 'seedream-v5.0'
                           and _effective_protocol(provider, model) == 'openai'
                           and (model_mode or provider.get('image_request_mode') or 'openai') in {'openai', 'openai-json'})
        if seedream and (ark or comfly_seedream):
            bounded = seedream
            alignment = seedream[1]['soon_size_multiple'] if comfly_seedream else None
        raw = source.get(model)
        if raw is None and bounded:
            raw = next((item for key, item in source.items() if str(key).casefold() == model.casefold()), None)
        raw = raw if isinstance(raw, Mapping) else {}
        normalized = _inferred_image_model_capabilities(model)
        if raw:
            # Explicit declarations are authoritative: the permissive defaults
            # inferred for unknown models (#135) must not leak into models that
            # declare their own capabilities.
            for key in ("arbitrary_size", "arbitrary_aspect_ratio", "arbitrary_resolution"):
                normalized.pop(key, None)
        for key in ("media_types", "sizes", "aspect_ratios", "resolutions"):
            if key in raw:
                normalized[key] = _string_list(raw.get(key))
        for key in ("min_width", "max_width", "min_height", "max_height", "max_reference_images"):
            if key in raw and raw.get(key) is not None:
                try:
                    normalized[key] = max(0, int(raw[key]))
                except (TypeError, ValueError, OverflowError):
                    continue
        for key in ("arbitrary_size", "arbitrary_aspect_ratio", "arbitrary_resolution"):
            if key in raw:
                normalized[key] = bool(raw.get(key))
        # fal 队列协议（fal.ai 平台兼容）的端点参数表：与视频 adapter_schema 同理，
        # 参数集来自服务商/fal 官方 schema，必须随能力一起存活，不能写死在代码里。
        if isinstance(raw.get("fal_request"), Mapping):
            normalized["fal_request"] = copy.deepcopy(dict(raw["fal_request"]))
        if is_soon_gemini_native_image_model(provider, model):
            # 已保存的 soon 能力表是旧推断（按变体模型名把基础模型锁在 1k）的快照，
            # 不是用户声明，所以档位/尺寸/比例以原生协议能力为准。
            normalized.update(_soon_gemini_native_capabilities(soon_gemini_native_model(provider, model)))
        if bounded:
            normalized.pop("sizes", None)
            if comfly_seedream:
                # #583: Comfly's saved 4.x size table was never sent. Use the 5.0 bounds, not those presets.
                raw = {key: value for key, value in raw.items() if key != 'sizes'}
            normalized.update(_bounded_image_capability(*bounded, raw, legacy_minimax=provider.get("id") == "minimax"))
            if alignment:
                normalized["size_alignment"] = alignment
        matting = soon_matting_mode(provider, model)
        if matting:
            normalized["matting"] = matting
        if matting == "single" and (runware := specs.get(SOON_RUNWARE_NB3_MODEL)):
            normalized.pop("sizes", None)
            normalized.update(_soon_runware_nb3_capability(runware, raw))
        if is_gemini_nb3_native_route(provider, model):
            # The canonical native capability supersedes a saved pre-8K catalog, including on explicit Gemini providers.
            normalized.update(_soon_gemini_native_capabilities(model))
            normalized["resolutions"].append("8k")
            normalized["sizes"].extend(GEMINI_NATIVE_NB3_8K_SIZES)
            if is_soon_native_layer_split_route(provider, model):
                normalized["layer_split"] = True
                normalized["upscale"] = ["2k", "4k", "8k"]
                normalized["svg_layering"] = True
        elif "resolutions" in normalized:
            normalized["resolutions"] = [tier for tier in normalized["resolutions"] if tier.strip().casefold() != "8k"]
        normalized.setdefault("media_types", ["image"])
        result[model] = normalized
    return result


def normalize_video_model_capabilities(value: Any, models: Sequence[str]) -> dict[str, dict[str, Any]]:
    """Return sanitized video capabilities, preserving provider overrides.

    Existing provider records predate per-model video capability metadata.  A
    conservative, common online-video capability profile keeps those records
    usable while still making explicit provider metadata authoritative.
    """
    source = value if isinstance(value, Mapping) else {}
    result: dict[str, dict[str, Any]] = {}
    for model in models:
        raw = source.get(model) if isinstance(source.get(model), Mapping) else {}
        normalized = _inferred_video_model_capabilities(model)
        for key in ("media_types", "sizes", "aspect_ratios", "resolutions", "qualities"):
            if key in raw:
                normalized[key] = _string_list(raw.get(key))
        for key in (
            "min_width", "max_width", "min_height", "max_height", "min_duration", "max_duration",
            "max_image_references", "max_video_references", "max_audio_references",
        ):
            if key in raw and raw.get(key) is not None:
                try:
                    normalized[key] = max(0, int(raw[key]))
                except (TypeError, ValueError):
                    continue
        for key in ("arbitrary_size", "arbitrary_aspect_ratio", "arbitrary_resolution", "arbitrary_quality"):
            if key in raw:
                normalized[key] = bool(raw.get(key))
        if isinstance(raw.get("adapter_schema"), Mapping):
            normalized["adapter_schema"] = copy.deepcopy(dict(raw["adapter_schema"]))
        result[model] = normalized
    return result


def _inferred_video_model_capabilities(model: str) -> dict[str, Any]:
    """Infer only the shared UI-safe envelope for an unannotated video model."""
    identifier = str(model or "").strip().lower().replace("_", "-")
    capability: dict[str, Any] = {
        "media_types": ["video"],
        "sizes": [
            "640x360", "854x480", "1280x720", "1920x1080",
            "360x640", "480x854", "720x1280", "1080x1920",
            "720x720", "1024x1024", "1280x544", "544x1280",
            "640x480", "480x640", "856x360", "360x856",
            "960x720", "720x960", "1440x1080", "1080x1440",
            "1920x816", "816x1920", "1080x1080", "1536x1536",
        ],
        "aspect_ratios": ["1:1", "4:3", "3:4", "16:9", "9:16", "21:9", "9:21"],
        "resolutions": ["", "auto", "480p", "720p", "1080p", "1k", "2k", "4k"],
        "qualities": ["auto", "standard", "high"],
        "min_duration": 1,
        "max_duration": 60,
        "max_image_references": 0,
        "max_video_references": 0,
        "max_audio_references": 0,
    }
    if any(token in identifier for token in ("t2v", "t2video", "text2video", "text-to-video")):
        pass
    elif any(token in identifier for token in ("i2v", "image2video", "image-to-video")):
        capability.update({
            "max_image_references": 1,
            "max_video_references": 0,
            "max_audio_references": 0,
        })
    elif any(token in identifier for token in ("multimodal", "multi-modal", "seedance", "doubao", "wan2", "3.0", "3.5")):
        capability.update({
            "max_image_references": 3,
            "max_video_references": 2,
            "max_audio_references": 3,
        })
    elif any(token in identifier for token in ("veo", "sora", "kling", "vidu")):
        capability["max_image_references"] = 1
    return capability


def _banana_aspect_ratios(identifier: str) -> list[str]:
    """Aspect-ratio set for a banana/gemini image model, per provider docs.

    Only the Nano Banana 2 family (3.1-Flash based) and gemini-nano-banana-3
    (#695, user decision) accept the extreme ratios 1:4 / 4:1 / 8:1 / 1:8;
    nano-banana and nano-banana-pro stay on the base set.
    Both sets include the 21:9 mirror 9:21 (paired provider size presets).
    """
    if (re.fullmatch(r"(?:gemini-)?nano-banana-(?:2|2\.1)(?:-(?:1k|2k|4k))?", identifier)
            or NANO_BANANA_3_MODEL.fullmatch(identifier)):
        return list(GEMINI_FLASH_IMAGE_ASPECT_RATIOS)
    if "nano-banana" not in identifier and "3.1-flash" in identifier:
        return list(GEMINI_FLASH_IMAGE_ASPECT_RATIOS)
    return list(GEMINI_ASPECT_RATIOS)


def _inferred_image_model_capabilities(model: str) -> dict[str, Any]:
    identifier = str(model or "").strip().lower()
    capability: dict[str, Any] = {"media_types": ["image"]}
    banana = re.fullmatch(r"(?:(?:gemini-)?nano-banana-(?:pro|2\.1|2)|gemini-nano-banana-3)(?:-(1k|2k|4k))?", identifier)
    if identifier == "nano-banana":
        capability.update({
            "aspect_ratios": list(GEMINI_ASPECT_RATIOS),
            "resolutions": ["1k"],
            "sizes": list(COMMON_IMAGE_SIZES["1k"]),
            "max_reference_images": 20,
        })
        return capability
    if identifier == "nano-banana-hd":
        capability.update({
            "aspect_ratios": list(GEMINI_ASPECT_RATIOS),
            "resolutions": ["2k", "4k"],
            "sizes": [*COMMON_IMAGE_SIZES["2k"], *COMMON_IMAGE_SIZES["4k"]],
            "max_reference_images": 20,
        })
        return capability
    if identifier in {"banana", "nano-banana-pro"}:
        banana_resolution = "1k"
    else:
        banana_resolution = banana.group(1) if banana else None
        if banana and not banana_resolution:
            banana_resolution = "1k"
    if banana_resolution:
        capability.update({
            "aspect_ratios": _banana_aspect_ratios(identifier),
            "resolutions": [banana_resolution],
            "sizes": list(COMMON_IMAGE_SIZES[banana_resolution]),
            "max_reference_images": (NANO_BANANA_3_MAX_REFERENCE_IMAGES
                                     if NANO_BANANA_3_MODEL.fullmatch(identifier) else 20),
        })
    elif identifier.startswith("gemini-") and "image" in identifier:
        capability.update({
            "aspect_ratios": _banana_aspect_ratios(identifier),
            "resolutions": ["1k", "2k", "4k"],
            "sizes": [size for values in COMMON_IMAGE_SIZES.values() for size in values],
            "max_reference_images": 20,
        })
    elif "gpt-image" in identifier or identifier.replace("_", "-").startswith("gptimage") or ("gpt" in identifier and "image" in identifier):
        # gpt 家族的参数形态与 banana 不同：banana 走 aspect_ratio + image_size，
        # gpt-image 只接受 size，像素由 app/core.py:gpt_image_2_request_size 按
        # 「比例 + 档位」换算（取整到 16 倍数、长边 ≤3840、总像素 ≤8294400、≤3:1）。
        # 因此不能用 COMMON_IMAGE_SIZES（banana 档位白名单）去校验 gpt 的 size：
        # 那会把 4:5 / 5:4 等合法选择误判成不兼容（#issue: 400 image_model 路由失败）。
        # size 交给服务商自校验，本地只锁比例和档位。
        capability.update({
            "aspect_ratios": list(GPT_IMAGE_ASPECT_RATIOS),
            "arbitrary_size": True,
            "resolutions": ["auto", "1k", "2k", "4k"],
            "max_reference_images": 20,
        })
    elif any(token in identifier for token in ("text-to-image", "text2image", "txt2img")):
        capability["max_reference_images"] = 0
    else:
        # Unknown model with no reliable capability data: be permissive rather than
        # over-restricting. ADR 0006 fail-fast applies to known families (gemini/banana/
        # gpt-image) with declared limits; unknown models defer to the provider, which
        # rejects truly unsupported parameters itself.
        capability.update({
            "arbitrary_size": True,
            "arbitrary_aspect_ratio": True,
            "arbitrary_resolution": True,
            "max_reference_images": 20,
        })
    return capability


def _resolve_display_model_name(provider: Mapping[str, Any], model: str, *, allowed: Sequence[str] | None = None) -> str:
    """Map a friendly display name (provider.model_names) back to the raw model id.

    The canvas renders model options with provider display names (e.g. "Nano
    Banana 2.1") while keeping the raw id as the value; generation requests may
    still carry the friendly name (manual entry, agent instructions), so routing
    resolves it against the provider's own name map before matching known models.
    """
    names = provider.get("model_names")
    if not isinstance(names, Mapping):
        return ""
    target = str(model or "").strip().lower()
    if not target:
        return ""
    for raw_id, label in names.items():
        model_id = str(raw_id).strip()
        if (allowed is None or model_id in allowed) and str(label or "").strip().lower() == target:
            return model_id
    return ""


def checked_image_models(provider: Mapping[str, Any]) -> list[str]:
    return _string_list(provider.get("image_models"))


def checked_image_model(provider: Mapping[str, Any], model: str) -> str:
    """Canonical ID for a checked model or its provider-local display alias."""
    model = str(model or "").strip()
    checked = checked_image_models(provider)
    if model in checked:
        return model
    return _resolve_display_model_name(provider, model, allowed=checked)


def route_image_generation(
    request: ImageGenerationRequest,
    providers: Sequence[Mapping[str, Any]],
    *,
    provider_id: str = "",
    model: str = "",
    bounded_image_specs: Mapping[str, Mapping[str, Any]] | None = None,
    allow_resolution_variant: Callable[[Mapping[str, Any], str], bool] | None = None,
) -> GenerationRoute:
    """Choose a compatible online model without modifying request parameters."""
    pinned_provider = str(provider_id or "").strip().lower()
    pinned_model = str(model or "").strip()
    request_snapshot = request.to_dict()
    candidates: list[tuple[Mapping[str, Any], str, dict[str, Any], list[str]]] = []

    for provider in providers:
        current_provider_id = str(provider.get("id") or "").strip().lower()
        if not current_provider_id or not bool(provider.get("enabled", True)):
            continue
        if pinned_provider and current_provider_id != pinned_provider:
            continue
        models = _string_list(provider.get("image_models"))
        available_models = provider.get("available_models") or {}
        discovered_models = _string_list(available_models.get("image_models")) if isinstance(available_models, Mapping) else []
        known_models = list(dict.fromkeys([*models, *discovered_models]))
        capabilities = normalize_image_model_capabilities(provider.get("image_model_capabilities"), known_models, provider,
                                                          bounded_image_specs=bounded_image_specs)
        resolution_tag = str(request_snapshot.get("resolution") or "").strip().lower()
        candidates_to_check: list[str] = []
        if pinned_model:
            effective_model = pinned_model
            if effective_model not in known_models:
                effective_model = _resolve_display_model_name(provider, effective_model) or effective_model
            variant = ""
            if resolution_tag in {"2k", "4k"} and (
                allow_resolution_variant is None or allow_resolution_variant(provider, effective_model)
            ):
                if effective_model == "nano-banana":
                    variant = "nano-banana-hd"
                elif not re.search(r"-(?:1k|2k|4k)$", effective_model):
                    variant = f"{effective_model}-{resolution_tag}"
            if variant in known_models:
                candidates_to_check.append(variant)
            if effective_model in known_models:
                candidates_to_check.append(effective_model)
        else:
            candidates_to_check.extend(models)
        for current_model in candidates_to_check:
            mismatches = _incompatible_parameters(request_snapshot, capabilities[current_model])
            if resolution_tag == "8k" and not is_gemini_nb3_native_route(provider, current_model) and "resolution" not in mismatches:
                mismatches.append("resolution")
            candidates.append((provider, current_model, capabilities[current_model], mismatches))
            if not mismatches:
                protocol = str(provider.get("protocol") or "openai").strip().lower()
                pins = []
                if pinned_provider:
                    pins.append("服务商")
                if pinned_model:
                    pins.append("模型")
                reason = f"手动固定{'和'.join(pins)}并通过能力校验" if pins else "自动匹配全部用户参数"
                return GenerationRoute(
                    provider_id=current_provider_id,
                    provider_name=str(provider.get("name") or current_provider_id),
                    model=current_model,
                    protocol=protocol,
                    adapter="cli" if protocol in CLI_PROTOCOLS else "http",
                    reason=reason,
                    request=copy.deepcopy(request_snapshot),
                )

    if not candidates:
        missing = []
        if pinned_provider:
            missing.append(f"服务商 {pinned_provider}")
        if pinned_model:
            missing.append(f"模型 {pinned_model}")
        target = " / ".join(missing) or "已启用的图片模型"
        raise ModelRoutingError(f"找不到{target}", code="image_model_not_found")

    best = min(candidates, key=lambda item: len(item[3]))
    target = "手动固定的模型" if pinned_model else ("手动固定服务商中的模型" if pinned_provider else "在线图片模型")
    raise ModelRoutingError(
        f"没有{target}完整支持本次请求{_capability_hint(*best, request_snapshot)}",
        incompatible_parameters=best[3],
    )


CAPABILITY_HINT_KEYS = {"aspect_ratio": "aspect_ratios", "resolution": "resolutions", "size": "sizes", "quality": "qualities"}


def _capability_hint(provider: Mapping[str, Any], model: str, capability: Mapping[str, Any], mismatches: Sequence[str], request: Mapping[str, Any]) -> str:
    """把「哪个参数超出该模型能力、该模型实际支持什么」写进路由错误文案。

    预检失败时前端只显示 message，光一句「不支持本次请求」无法自查。
    典型场景：节点上残留 banana 的 1:4，切到 gpt-image 家族（长宽比上限 3:1）后
    aspect_ratio 不兼容——文案里直接给出该模型支持的比例清单和本次请求值。
    """
    parts = []
    for parameter in mismatches:
        if parameter in {"reference_count", "image_reference_count", "video_reference_count", "audio_reference_count"}:
            # #274 MOSS：max_reference_images=0 时只报参数名用户无法自查，直接说人话。
            if capability.get("max_reference_images") == 0:
                parts.append(f"{model} 不支持参考图/垫图，请移除接入的上游图像（或换支持垫图的模型）")
                continue
        key = CAPABILITY_HINT_KEYS.get(parameter)
        if not key:
            continue
        allowed = capability.get(key) or []
        if not isinstance(allowed, (list, tuple)) or not allowed or "*" in allowed:
            continue
        listed = "/".join(str(item) for item in allowed)
        parts.append(f"{model} 的 {parameter} 支持 {listed}，本次请求是 {request.get(parameter)}")
    return f"（{'；'.join(parts)}）" if parts else ""


def route_video_generation(
    request: VideoGenerationRequest,
    providers: Sequence[Mapping[str, Any]],
    *,
    provider_id: str = "",
    model: str = "",
    adapter_incompatible_parameters: Callable[
        [VideoGenerationRequest, Mapping[str, Any], str], Iterable[str]
    ] | None = None,
) -> GenerationRoute:
    """Choose a compatible online-video model without changing user parameters."""
    pinned_provider = str(provider_id or "").strip().lower()
    pinned_model = str(model or "").strip()
    request_snapshot = request.to_dict()
    candidates: list[tuple[Mapping[str, Any], str, dict[str, Any], list[str]]] = []

    for provider in providers:
        current_provider_id = str(provider.get("id") or "").strip().lower()
        if not current_provider_id or not bool(provider.get("enabled", True)):
            continue
        if pinned_provider and current_provider_id != pinned_provider:
            continue
        models = _string_list(provider.get("video_models"))
        capabilities = normalize_video_model_capabilities(provider.get("video_model_capabilities"), models)
        for current_model in models:
            if pinned_model and current_model != pinned_model:
                continue
            protocol = _effective_protocol(provider, current_model)
            mismatches = _incompatible_video_parameters(request_snapshot, capabilities[current_model])
            if adapter_incompatible_parameters is not None:
                mismatches.extend(
                    str(name).strip()
                    for name in (adapter_incompatible_parameters(request, provider, current_model) or ())
                    if str(name).strip()
                )
            if protocol not in VIDEO_EXECUTION_PROTOCOLS:
                mismatches.append("protocol")
            mismatches = list(dict.fromkeys(mismatches))
            candidates.append((provider, current_model, capabilities[current_model], mismatches))
            if not mismatches:
                pins = []
                if pinned_provider:
                    pins.append("服务商")
                if pinned_model:
                    pins.append("模型")
                reason = f"手动固定{'和'.join(pins)}并通过能力校验" if pins else "自动匹配全部用户参数"
                return GenerationRoute(
                    provider_id=current_provider_id,
                    provider_name=str(provider.get("name") or current_provider_id),
                    model=current_model,
                    protocol=protocol,
                    adapter="cli" if protocol in CLI_PROTOCOLS else "http",
                    reason=reason,
                    request=copy.deepcopy(request_snapshot),
                )

    if not candidates:
        missing = []
        if pinned_provider:
            missing.append(f"服务商 {pinned_provider}")
        if pinned_model:
            missing.append(f"模型 {pinned_model}")
        target = " / ".join(missing) or "已启用的视频模型"
        raise ModelRoutingError(f"找不到{target}", code="video_model_not_found")

    best = min(candidates, key=lambda item: len(item[3]))
    target = "手动固定的模型" if pinned_model else ("手动固定服务商中的模型" if pinned_provider else "在线视频模型")
    if "protocol" in best[3]:
        best_provider, best_model = best[0], best[1]
        best_protocol = _effective_protocol(best_provider, best_model)
        if best_protocol in CLI_PROTOCOLS:
            message = f"{target}不可执行：当前 CLI 协议没有在线视频适配器"
        else:
            message = f"{target}不可执行：协议 {best_protocol or 'unknown'} 没有在线视频适配器"
        raise ModelRoutingError(
            message,
            incompatible_parameters=best[3],
            code="no_compatible_video_model",
        )
    raise ModelRoutingError(
        f"没有{target}完整支持本次请求",
        incompatible_parameters=best[3],
        code="no_compatible_video_model",
    )


def _capability_option_match(value: Any, options: Iterable[Any]) -> bool:
    """档位比对按大小写不敏感：model_specs 的展示值是 `2K`/`HD`，服务商能力表里常写 `2k`/`hd`。

    两者本来指同一档，精确比对会把合法请求误判为“不兼容参数”而 400（#330 的 MiniMax 2K/4K 就撞过）。
    这里只放宽大小写，不做模糊匹配：不在列表里的值照样判不兼容。
    """
    if value is None:
        return True
    wanted = str(value).strip().casefold()
    return any(str(option).strip().casefold() == wanted for option in options)


def _incompatible_common_parameters(request: Mapping[str, Any], capability: Mapping[str, Any]) -> list[str]:
    incompatible: list[str] = []
    media_types = capability.get("media_types") or []
    if request.get("media_type") not in media_types and "*" not in media_types:
        incompatible.append("media_type")

    sizes = capability.get("sizes") or []
    requested_size = request.get("size")
    size_supported = bool(capability.get("arbitrary_size") or "*" in sizes or _capability_option_match(requested_size, sizes))
    if not size_supported:
        incompatible.append("size")

    aspect_ratios = capability.get("aspect_ratios") or []
    requested_aspect_ratio = request.get("aspect_ratio")
    if requested_aspect_ratio is not None and not capability.get("arbitrary_aspect_ratio") and "*" not in aspect_ratios and not _capability_option_match(requested_aspect_ratio, aspect_ratios):
        incompatible.append("aspect_ratio")

    resolutions = capability.get("resolutions") or []
    requested_resolution = request.get("resolution")
    if requested_resolution is not None and not capability.get("arbitrary_resolution") and "*" not in resolutions and not _capability_option_match(requested_resolution, resolutions):
        incompatible.append("resolution")

    for key, minimum_key, maximum_key in (
        ("width", "min_width", "max_width"),
        ("height", "min_height", "max_height"),
    ):
        value = request.get(key)
        if value is None:
            continue
        if size_supported:
            continue
        minimum = capability.get(minimum_key)
        maximum = capability.get(maximum_key)
        if minimum is None or maximum is None or value < minimum or value > maximum:
            incompatible.append(key)

    return list(dict.fromkeys(incompatible))


def _bounded_image_geometry_errors(request: Mapping[str, Any], capability: Mapping[str, Any]) -> list[str]:
    size = request.get("size")
    width, height = request.get("width"), request.get("height")
    if size and str(size).strip().lower() != "auto":
        pair = re.fullmatch(r"\s*([0-9]{1,9})\s*[xX*]\s*([0-9]{1,9})\s*", str(size))
        if not pair:
            return ["size"]
        parsed_width, parsed_height = map(int, pair.groups())
        if (width is not None and width != parsed_width) or (height is not None and height != parsed_height):
            return ["size"]
        width, height = parsed_width, parsed_height
    if size is not None and "sizes" in capability and not _capability_option_match(size, capability["sizes"]):
        return ["size"]
    if width is None and height is None:
        return []
    if width is None or height is None or width <= 0 or height <= 0:
        return ["size"]
    # 固定尺寸表之外的像素发不出去，自动路由不能把它分给这类模型 (#680)。
    if (table := capability.get("size_table")) and f"{width}x{height}" not in {
            value for row in table.values() for value in row.values()}:
        return ["size"]
    pixels = width * height
    if (not capability["min_pixels"] <= pixels <= capability["max_pixels"]
            or max(width, height) > capability["max_ratio"] * min(width, height)):
        return ["size"]
    return [key for key, dimension in (("width", width), ("height", height))
            if (dimension < capability.get(f"min_{key}", dimension)
                or dimension > capability.get(f"max_{key}", dimension))]


def _incompatible_parameters(request: Mapping[str, Any], capability: Mapping[str, Any]) -> list[str]:
    incompatible = _incompatible_common_parameters(request, capability)
    if capability.get("spec_model"):
        incompatible = [key for key in incompatible if key not in {"size", "width", "height"}]
        incompatible.extend(_bounded_image_geometry_errors(request, capability))
        ratio = request.get("aspect_ratio")
        if ratio is not None and capability["aspect_ratio_mode"] == "bounded":
            if _image_ratio_within_bound(str(ratio), capability["max_ratio"]):
                incompatible = [key for key in incompatible if key != "aspect_ratio"]
            else:
                incompatible.append("aspect_ratio")
    maximum_references = capability.get("max_reference_images")
    reference_count = int(request.get("reference_count") or 0)
    if reference_count and maximum_references is None:
        incompatible.append("reference_count")
    elif maximum_references is not None and reference_count > maximum_references:
        incompatible.append("reference_count")
    return list(dict.fromkeys(incompatible))


def _incompatible_video_parameters(request: Mapping[str, Any], capability: Mapping[str, Any]) -> list[str]:
    incompatible = _incompatible_common_parameters(request, capability)

    qualities = capability.get("qualities") or []
    if not capability.get("arbitrary_quality") and "*" not in qualities and request.get("quality") not in qualities:
        incompatible.append("quality")

    duration = request.get("duration")
    minimum_duration = capability.get("min_duration")
    maximum_duration = capability.get("max_duration")
    if duration is not None and (
        minimum_duration is None or maximum_duration is None or duration < minimum_duration or duration > maximum_duration
    ):
        incompatible.append("duration")

    for request_key, capability_key, incompatible_name in (
        ("image_reference_count", "max_image_references", "image_reference_count"),
        ("video_reference_count", "max_video_references", "video_reference_count"),
        ("audio_reference_count", "max_audio_references", "audio_reference_count"),
    ):
        count = int(request.get(request_key) or 0)
        maximum = capability.get(capability_key)
        if count and (maximum is None or count > maximum):
            incompatible.append(incompatible_name)
    return list(dict.fromkeys(incompatible))


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, (list, tuple)):
        return []
    result: list[str] = []
    for item in value:
        text = str(item or "").strip()
        if text and text not in result:
            result.append(text)
    return result
