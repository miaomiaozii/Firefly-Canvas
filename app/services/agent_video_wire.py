"""Local #572 admission for the single supported Agent video wire profile."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from urllib.parse import quote

import httpx
from fastapi import HTTPException
from PIL import Image, ImageOps

import app.services as _svc
from app.core import PROJECT_MEDIA_ADAPTER_SCHEME, CanvasVideoRequest, provider_protocol


AGENT_VIDEO_MODEL = 'openrouter/google/veo-3.1'
SOON_VIDEO_CHANNEL = 'openrouter'
SOON_VIDEO_CHANNEL_HEADER = 'x-studio-channel-group'
SOON_VIDEO_REQUEST_MODEL_HEADER = 'x-studio-request-model'
_SOON_HOST = 'https://api.soonstudio.ai'
_SOON_BASES = frozenset(f'{_SOON_HOST}{port}{path}' for port in ('', ':443') for path in ('', '/', '/v1', '/v1/'))
_PROFILE = 'agent-soon-v2'
_BINDING = re.compile(fr'{_PROFILE}:[0-9a-f]{{64}}')
_LEGACY_RECEIPT_PROFILE = 'agent-soon-v1'
_LEGACY_RECEIPT_BINDING = re.compile(fr'{_LEGACY_RECEIPT_PROFILE}:[0-9a-f]{{64}}')
_FIRST_FRAME_MAX_BYTES = 10 * 1024 * 1024
_FIRST_FRAME_MAX_PIXELS = 24_000_000
_VIDEO_SIZES = {'720p': {'16:9': (1280, 720), '9:16': (720, 1280)}}
_TASK_ID = re.compile(r'[A-Za-z0-9_][A-Za-z0-9_.-]{0,159}')


def soon_video_submit_url(base_url: str) -> str:
    return f'{base_url}/openrouter/v1/videos'


def soon_video_status_url(submit_url: str, task_id: str) -> str:
    return f'{submit_url}/{quote(task_id, safe="")}'


AGENT_VIDEO_SUBMIT_URL = soon_video_submit_url(_SOON_HOST)


@dataclass(frozen=True)
class AgentVideoFirstFrame:
    adapter_url: str = field(repr=False)
    sha256: str = field(repr=False)


@dataclass(frozen=True)
class AgentVideoPlan:
    provider_id: str
    model: str
    prompt: str = field(repr=False)
    duration: int
    aspect_ratio: str
    resolution: str
    generate_audio: bool
    seed: int | None
    first_frame: AgentVideoFirstFrame | None = field(repr=False)
    binding: str = field(repr=False)

    def public_preview(self) -> dict:
        preview = {
            'provider_id': self.provider_id, 'provider_name': 'soon', 'model': self.model,
            'prompt': self.prompt, 'n': 1, 'duration': self.duration, 'aspect_ratio': self.aspect_ratio,
            'resolution': self.resolution, 'generate_audio': self.generate_audio,
            'input_mode': 'first_frame' if self.first_frame else 'text',
        }
        if self.seed is not None:
            preview['seed'] = self.seed
        return preview


def _unavailable(message: str, *, code: str = 'agent_video_adapter_unavailable') -> HTTPException:
    return HTTPException(status_code=400, detail={'code': code, 'message': message})


def agent_video_profile_available(provider: Mapping, model: str) -> bool:
    configured_models = provider.get('video_models')
    capabilities = provider.get('video_model_capabilities')
    capability = capabilities.get(model) if isinstance(capabilities, Mapping) else None
    base = provider.get('base_url')
    return (
        model == AGENT_VIDEO_MODEL
        and provider.get('enabled', True) is True
        and isinstance(configured_models, (list, tuple)) and model in configured_models
        and isinstance(base, str) and base in _SOON_BASES
        and provider_protocol(provider) == 'openai'
        and not provider.get('video_generation_endpoint')
        and not (isinstance(capability, Mapping) and 'adapter_schema' in capability)
        and not any(isinstance(overrides := provider.get(key), Mapping) and model in overrides
                    for key in ('model_protocols', 'model_request_modes'))
    )


@dataclass(frozen=True)
class _AgentVideoRoute:
    provider_id: str
    model: str
    configured_base: str = field(repr=False)
    authorization: str = field(repr=False)

    @property
    def request_model(self) -> str:
        # The catalog ID includes the channel; the model sent to Soon does not.
        return self.model.split('/', 1)[1]

    @property
    def headers(self) -> dict[str, str]:
        return {'Accept': 'application/json', 'Content-Type': 'application/json',
                'Authorization': self.authorization, SOON_VIDEO_CHANNEL_HEADER: SOON_VIDEO_CHANNEL,
                SOON_VIDEO_REQUEST_MODEL_HEADER: self.request_model}

    def _bind(self, purpose: str, fields: object, *, legacy_receipt: bool = False) -> str:
        # Domain-separate the approval plan and receipt, and never persist the bearer itself.
        profile = _LEGACY_RECEIPT_PROFILE if legacy_receipt else _PROFILE
        identity = [profile, purpose, self.provider_id, self.model, self.configured_base,
                    AGENT_VIDEO_SUBMIT_URL, SOON_VIDEO_CHANNEL_HEADER, SOON_VIDEO_CHANNEL]
        if not legacy_receipt:
            identity.extend((SOON_VIDEO_REQUEST_MODEL_HEADER, self.request_model))
        message = json.dumps([*identity, fields], ensure_ascii=True, separators=(',', ':'),
                             sort_keys=True).encode('ascii')
        return f'{profile}:' + hmac.new(self.authorization.encode('ascii'), message, hashlib.sha256).hexdigest()

    def plan_binding(self, payload: CanvasVideoRequest, first_frame: AgentVideoFirstFrame | None) -> str:
        return self._bind('plan', [payload.prompt, payload.duration, payload.aspect_ratio, payload.resolution,
                                   payload.generate_audio, payload.seed,
                                   [first_frame.adapter_url, first_frame.sha256] if first_frame else None])

    def task_url(self, task_id: str) -> str:
        return soon_video_status_url(AGENT_VIDEO_SUBMIT_URL, task_id)

    def _receipt_binding(self, task_id: str, *, legacy: bool = False) -> str:
        status_url = self.task_url(task_id)
        return self._bind('receipt', [task_id, status_url, f'{status_url}/content?index=0'], legacy_receipt=legacy)

    def receipt(self, task_id: str) -> dict[str, str]:
        return {'provider_id': self.provider_id, 'model': self.model, 'task_id': task_id,
                'binding': self._receipt_binding(task_id)}

    def valid_task_id(self, task_id: object) -> bool:
        return (isinstance(task_id, str) and bool(_TASK_ID.fullmatch(task_id))
                and self.authorization.removeprefix('Bearer ') not in task_id)


def _route(provider: Mapping, model: str) -> _AgentVideoRoute:
    if not provider.get('id') or not agent_video_profile_available(provider, model):
        raise _unavailable('此平台或模型不符合 Agent 视频首发配置。')
    try:
        authorization = httpx.Headers(_svc._main('api_headers')(provider=provider, model=model)).get('Authorization', '')
    except Exception:
        raise _unavailable('Agent 视频无法读取原平台凭据。') from None
    if not re.fullmatch(r'Bearer [!-~]+', authorization):
        raise _unavailable('Agent 视频无法读取原平台凭据。')
    return _AgentVideoRoute(provider['id'], model, provider['base_url'], authorization)


def _frame_data_url(frame: AgentVideoFirstFrame) -> str:
    try:
        # A project handle plus the hash of these exact bytes prevents a same-ID asset replacement.
        path = Path(_svc._main('project_media_adapter_path')(frame.adapter_url, 'image'))
        with path.open('rb') as handle:
            content = handle.read(_FIRST_FRAME_MAX_BYTES + 1)
        if (not content or len(content) > _FIRST_FRAME_MAX_BYTES
                or not hmac.compare_digest(hashlib.sha256(content).hexdigest(), frame.sha256)):
            raise ValueError
        with Image.open(BytesIO(content)) as source:
            if (source.format not in {'JPEG', 'PNG', 'WEBP'} or getattr(source, 'is_animated', False)
                    or source.width * source.height > _FIRST_FRAME_MAX_PIXELS):
                raise ValueError
            jpeg = source.format == 'JPEG'
            source.verify()
        with Image.open(BytesIO(content)) as source:
            frame_image = ImageOps.exif_transpose(source).convert('RGB' if jpeg else 'RGBA')
            frame_image.thumbnail((2048, 2048), Image.Resampling.LANCZOS)
            # Re-encode pixels without EXIF or other source metadata.
            clean = Image.new(frame_image.mode, frame_image.size)
            clean.paste(frame_image)
            output = BytesIO()
            clean.save(output, format='JPEG' if jpeg else 'PNG', **({'quality': 90} if jpeg else {}))
        if output.tell() > _FIRST_FRAME_MAX_BYTES:
            raise ValueError
        mime = 'image/jpeg' if jpeg else 'image/png'
        return f'data:{mime};base64,' + base64.b64encode(output.getvalue()).decode('ascii')
    except Exception:
        raise _unavailable('首帧必须是当前项目中内容未变的受支持图片。', code='agent_video_first_frame_invalid') from None


def _prepare(payload: CanvasVideoRequest, provider: Mapping, first_frame: AgentVideoFirstFrame | None):
    route = _route(provider, payload.model)
    if payload.provider_id != route.provider_id:
        raise _unavailable('Agent 视频不能更换已选定的平台。')
    dimensions = _VIDEO_SIZES.get(payload.resolution, {}).get(payload.aspect_ratio)
    if (not payload.prompt.strip() or payload.duration not in (4, 6, 8) or not dimensions
            or payload.media_type != 'video'
            or payload.quality != 'auto' or payload.videos or payload.audios
            or payload.enhance_prompt or payload.enable_upsample or payload.watermark
            or payload.camera_fixed or payload.camerafixed or payload.return_last_frame
            or payload.multimodal or payload.trusted_asset
            or (payload.seed is not None and not 0 <= payload.seed <= 2**32 - 1)):
        raise _unavailable('Agent 视频参数超出已验证的 Soon 视频范围。', code='unsupported_video_adapter_parameters')
    width, height = dimensions
    if ((payload.size and payload.size != f'{width}x{height}') or payload.width not in (None, width)
            or payload.height not in (None, height)):
        raise _unavailable('Agent 视频尺寸必须与实际发送的分辨率和比例一致。', code='unsupported_video_adapter_parameters')
    frame_url = None
    if first_frame is not None or payload.images:
        if (type(first_frame) is not AgentVideoFirstFrame or len(payload.images) != 1
                or not isinstance(first_frame.adapter_url, str)
                or not first_frame.adapter_url.startswith(f'{PROJECT_MEDIA_ADAPTER_SCHEME}://')
                or not isinstance(first_frame.sha256, str) or not re.fullmatch(r'[0-9a-f]{64}', first_frame.sha256)
                or payload.images[0].url != first_frame.adapter_url or payload.images[0].role != 'first_frame'
                or payload.images[0].kind not in ('', 'image')):
            raise _unavailable('Agent 视频只支持一张明确标记的项目首帧。', code='agent_video_first_frame_invalid')
        frame_url = _frame_data_url(first_frame)
    plan = AgentVideoPlan(route.provider_id, route.model, payload.prompt, payload.duration, payload.aspect_ratio,
                          payload.resolution, payload.generate_audio, payload.seed, first_frame,
                          route.plan_binding(payload, first_frame))
    return plan, route, frame_url


def prepare_agent_video_plan(payload: CanvasVideoRequest, provider: Mapping, *,
                             first_frame: AgentVideoFirstFrame | None = None) -> AgentVideoPlan:
    """Validate and preview the effective wire without contacting the provider."""
    plan, _, _ = _prepare(payload, provider, first_frame)
    return plan


def _prepare_agent_video_execution(payload: CanvasVideoRequest, provider: Mapping, plan: AgentVideoPlan):
    if type(plan) is not AgentVideoPlan:
        raise _unavailable('Agent 视频必须使用已封存的执行计划。')
    current, route, frame_url = _prepare(payload, provider, plan.first_frame)
    if (not isinstance(plan.binding, str) or not _BINDING.fullmatch(plan.binding)
            or not hmac.compare_digest(current.binding, plan.binding)):
        raise _unavailable('Agent 视频执行计划或平台凭据已变更。', code='agent_video_plan_changed')
    return current, route, frame_url


def _open_agent_video_receipt(provider: Mapping, receipt: Mapping, model: str) -> tuple[_AgentVideoRoute, str]:
    route = _route(provider, model)
    if isinstance(receipt, Mapping):
        task_id = receipt.get('task_id')
        binding = receipt.get('binding')
        if (receipt.get('provider_id') == route.provider_id and receipt.get('model') == route.model
                and route.valid_task_id(task_id) and isinstance(binding, str)):
            # An authentic v1 receipt can still read its original result; a bad v2 never falls back.
            legacy = bool(_LEGACY_RECEIPT_BINDING.fullmatch(binding))
            if (legacy or _BINDING.fullmatch(binding)) and hmac.compare_digest(
                    route._receipt_binding(task_id, legacy=legacy), binding):
                return route, task_id
    raise _unavailable('无法核验 Agent 视频原回执、通道或账号。', code='agent_video_receipt_mismatch')


def validate_agent_video_receipt(provider: Mapping, receipt: Mapping, model: str) -> bool:
    """Verify the original receipt without sending a GET."""
    _open_agent_video_receipt(provider, receipt, model)
    return True
