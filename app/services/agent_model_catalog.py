"""Local, read-only discovery of the image routes an Agent may select."""
from __future__ import annotations

import re
import shutil
from difflib import SequenceMatcher
from urllib.parse import urlsplit

from fastapi import HTTPException

from app import core
from app.services import generation, providers, soon_h3_fal as h3
from app.services.agent_errors import agent_error
from app.services.agent_image_settings import allowed_aspect_ratios
from firefly_generation import (
    ImageGenerationRequest,
    ModelRoutingError,
    checked_image_models,
    soon_gemini_native_model,
)


_RATIO = re.compile(r'[1-9][0-9]{0,8}:[1-9][0-9]{0,8}')
_RESOLUTION = re.compile(r'(?:auto|[1-9][0-9]{0,2}k|[1-9][0-9]{1,4}p|[1-9][0-9]{0,4}[x*][1-9][0-9]{0,4}|sd|hd|fhd|uhd)', re.I)
_QUALITY = re.compile(r'auto|low|medium|high', re.I)
_OUTPUT_FORMAT = re.compile(r'png|jpeg|webp')
_UNKNOWN = {
    'aspect_ratios': '未声明可验证的比例选项。',
    'resolutions': '默认手动生图请求没有可验证的分辨率写入值。',
    'qualities': '默认手动生图请求没有可验证的画质写入值。',
    'output_formats': '默认手动生图请求没有可验证的图片格式写入值。',
    'max_count': '未声明可验证的单次出图张数上限。',
}


def _agent_model_catalog_http_target(url: str) -> bool:
    if not url or any(char.isspace() for char in url):
        return False
    try:
        target = urlsplit(url)
        port = target.port
    except ValueError:
        return False
    return target.scheme in ('http', 'https') and bool(target.hostname) and port != 0


def _agent_model_catalog_http_images(provider, *, allow_edits: bool) -> bool:
    if _agent_model_catalog_http_target(providers.provider_endpoint_url(provider, 'image_generation_endpoint', '/v1/images/generations')):
        return True
    return allow_edits and _agent_model_catalog_http_target(providers.provider_endpoint_url(provider, 'image_edit_endpoint', '/v1/images/edits'))


def _agent_model_catalog_dispatch(main, provider, model: str, caps: dict, account_key: str, private: set[str]) -> bool:
    # The H3 queue adapter precedes the legacy adapters and requires a local account key.
    if h3.matches(provider, model):
        return bool(account_key) and not (core.is_codex_provider(provider) or core.is_gemini_cli_provider(provider))
    provider = providers._soon_url_auto_provider(provider, model)
    provider_id = provider['id']
    if provider_id == 'modelscope':
        key = providers.modelscope_api_key()
        private.add(key)
        return _agent_model_catalog_http_target(core.modelscope_image_api_root()) and bool(key)
    if core.is_codex_provider(provider):
        exe = main.gpt_image_2_skill_executable()
        if not exe or not shutil.which(exe):
            return False
        auth_data = core.gpt_image_2_skill_auth_json(providers.gpt_image_2_skill_auth_file())
        token = core.gpt_image_2_skill_access_token(auth_data)
        key = providers.gpt_image_2_skill_api_key(auth_data)
        private.update((token, key, 'GPT_IMAGE_2_SKILL_API_KEY', 'OPENAI_API_KEY'))
        return bool(token or key)
    if core.is_gemini_cli_provider(provider):
        exe = main.gemini_cli_executable()
        return bool(exe and shutil.which(exe))
    if generation.is_comfyui_provider(provider):
        return _agent_model_catalog_http_target(generation.comfyui_api_root(provider))
    if core.is_runninghub_provider(provider):
        entry = core.runninghub_entry_config_from_model(provider, model)
        return _agent_model_catalog_http_target(core.runninghub_endpoint_url(provider, '')) and bool(
            providers.runninghub_api_key(provider, use_wallet=not entry))
    if not account_key:
        return False
    if core.effective_protocol(provider, model) == 'gemini':
        return _agent_model_catalog_http_target(providers.gemini_endpoint_url(provider, soon_gemini_native_model(provider, model)))
    if core.is_volcengine_provider(provider):
        return _agent_model_catalog_http_target(providers.volcengine_endpoint_url(provider))
    base = (provider.get('base_url') or main.AI_BASE_URL or '').rstrip('/')
    if not _agent_model_catalog_http_target(base):
        return False
    accepts_refs = caps.get('max_reference_images') != 0
    if core.is_minimax_provider(provider):
        return _agent_model_catalog_http_images(provider, allow_edits=accepts_refs)
    mode = core.effective_image_request_mode(provider, model)
    if mode == 'openai-responses':
        return _agent_model_catalog_http_target(providers.provider_endpoint_url(provider, 'image_generation_endpoint', '/v1/responses'))
    if mode == 'openai-video-proxy':
        return True  # Uses a fixed path under the effective base URL, not image endpoint overrides.
    if mode == 'fal':
        spec = core.fal_request_spec(provider, model)
        return accepts_refs and _agent_model_catalog_http_target(
            generation.fal_queue_paths(base, spec['endpoint'] or model, prefix=spec['path_prefix']))
    json_only = mode == 'openai-json' or core.is_apimart_provider(provider)
    return _agent_model_catalog_http_images(provider, allow_edits=accepts_refs and not json_only)


def _agent_model_catalog_route_candidate(provider, model: str, caps: dict) -> bool:
    # Membership is not a dry run of a particular prompt, size or reference collection.
    size = next((option for option in caps.get('sizes', ()) if option != '*'), '')
    request = ImageGenerationRequest(prompt='', size=size, width=None, height=None, aspect_ratio=None, resolution=None)
    # Media is rebuilt from the checked Fal entry; isolating it would remove its source.
    directory = provider if model == h3.MEDIA_MODEL else {
        **provider, 'image_models': [model], 'image_model_capabilities': {model: caps},
    }
    try:
        core.route_configured_image_generation(request, [directory], provider_id=provider['id'], model=model)
    except ModelRoutingError:
        return False
    return True


def _agent_model_catalog_public_label(value: str, private: set[str]) -> bool:
    if not value or '://' in value or any(ord(char) < 32 or ord(char) == 127 for char in value):
        return False
    # Even an explicitly public configuration field can contain a pasted credential.
    folded = value.casefold()
    return not any(folded == secret or (len(secret) >= 8 and secret in folded) for secret in private)


def _load_agent_model_catalog_providers(main):
    try:
        return main.load_api_providers(read_only=True)
    except (HTTPException, OSError, ValueError, TypeError):
        raise agent_error(503, 'SERVER_NOT_READY', '无法读取生图服务商配置。',
                          '请在全局设置检查服务商配置后重试。') from None


def _agent_model_catalog_eligible_pairs(configured=None):
    main = core._app_main()
    if configured is None:
        configured = _load_agent_model_catalog_providers(main)
    account_keys = {provider_id: core.strip_auth_scheme(main.provider_env_key_value(provider_id))
                    for provider_id in dict.fromkeys(provider['id'] for provider in configured)}
    private = {core.provider_key_env(provider_id) for provider_id in account_keys}
    private.update(account_keys.values())
    private.update(value for provider in configured for item in ('api_key', 'wallet_api_key', 'volcengine_secret_access_key')
                   if (value := provider.get(item)))
    if any(core.is_runninghub_provider(provider) for provider in configured):
        private.update((core.runninghub_wallet_key_env(), providers.runninghub_wallet_key_value()))
    seen = set()
    eligible = []
    for provider in configured:
        provider_id = provider['id']
        if provider_id in seen:
            continue
        seen.add(provider_id)
        if not provider.get('enabled', True):
            continue
        # Discovery alone must not admit a model or variant on the canvas.
        checked = core.effective_image_provider({key: value for key, value in provider.items() if key != 'available_models'})
        models = checked_image_models(checked)
        if not models:
            continue
        capabilities = core.normalize_configured_image_capabilities(checked.get('image_model_capabilities'), models, checked)
        for model in models:
            caps = capabilities[model]
            if not _agent_model_catalog_route_candidate(checked, model, caps):
                continue
            try:
                if not _agent_model_catalog_dispatch(main, checked, model, caps, account_keys[provider_id], private):
                    continue
            except (HTTPException, OSError, ValueError):
                continue
            eligible.append((checked, model, caps))
    private = {value.casefold() for item in private if (value := core.strip_auth_scheme(item))}
    for provider, model, caps in eligible:
        provider_id = provider['id']
        if not _agent_model_catalog_public_label(provider_id, private) or not _agent_model_catalog_public_label(model, private):
            continue
        name = provider.get('name') or provider_id
        yield {**provider, 'name': name if _agent_model_catalog_public_label(name, private) else provider_id}, model, caps


def _agent_model_catalog_options(values, pattern):
    return list(dict.fromkeys(item for item in (values or ()) if isinstance(item, str) and pattern.fullmatch(item))) or None


def image_spec_candidate_options(model: str, caps: dict) -> dict:
    """Catalog candidates, not a promise that a particular adapter emits them."""
    params = (core.model_spec_for(model) or {}).get('parameters') or {}
    resolutions = caps.get('resolutions')
    if not resolutions and caps.get('arbitrary_resolution'):
        resolutions = params.get('resolution', {}).get('options') or params.get('image_size', {}).get('options')
    return {
        'resolution': _agent_model_catalog_options(resolutions, _RESOLUTION),
        'quality': _agent_model_catalog_options(params.get('quality', {}).get('options'), _QUALITY),
        'outputFormat': _agent_model_catalog_options(params.get('output_format', {}).get('options'), _OUTPUT_FORMAT),
    }


def _agent_model_catalog_public_capabilities(provider, model: str, caps: dict) -> dict:
    from app.services.agent_image_spec_validation import validate_spec_patch

    limits = (core.model_spec_for(model) or {}).get('limits') or {}
    ratios = allowed_aspect_ratios(provider, model, core.model_spec_for)
    count = limits.get('n')
    # The list has no source node or graph; prove the defaults of a manual image request.
    node = {'type': 'smart-image', 'runSettings': {
        'provider_id': provider['id'], 'model': model, 'routingMode': 'manual',
    }}
    options = {
        public: validate_spec_patch(node, {}, [provider], {}, options_for=field)
        for public, field in (('resolutions', 'resolution'), ('qualities', 'quality'), ('output_formats', 'outputFormat'))
    }
    capabilities = {
        'aspect_ratios': _agent_model_catalog_options(ratios, _RATIO) if caps.get('aspect_ratios') or caps.get('arbitrary_aspect_ratio') else None,
        **options,
        # A provider/model limit is distinct from the project's fan-out ceiling.
        'max_count': count if type(count) is int and count > 0 else None,
    }
    return {**capabilities, 'unknown_fields': {key: _UNKNOWN[key] for key, value in capabilities.items() if not value}}


def list_agent_image_models(*, configured=None) -> list[dict]:
    """List locally eligible checked pairs without probing upstream health or accounts."""
    rows = []
    for provider, model, caps in _agent_model_catalog_eligible_pairs(configured):
        row = {'provider_id': provider['id'], 'provider_name': provider['name'],
               'model': model, **_agent_model_catalog_public_capabilities(provider, model, caps)}
        if display_name := core.h3_image_model_display_names(provider).get(model):
            row.update(display_name=display_name, max_reference_images=caps['max_reference_images'])
        rows.append(row)
    return rows


def list_agent_model_catalog() -> dict:
    from app.services.agent_video import model_catalog

    # Image and video must use the same read-only provider snapshot.
    configured = _load_agent_model_catalog_providers(core._app_main())
    return {'models': list_agent_image_models(configured=configured), **model_catalog(configured)}


def _agent_model_catalog_near_matches(pairs, provider_id: str, model: str) -> list[dict]:
    candidates = []
    for provider, canonical, _ in pairs:
        candidate_provider = provider['id']
        alias = (provider.get('model_names') or {}).get(canonical, '')
        exact = core.checked_effective_image_model(provider, model) == canonical
        similarity = max(SequenceMatcher(None, model.casefold(), name.casefold()).ratio() for name in (canonical, alias))
        if exact or similarity >= 0.5 or candidate_provider == provider_id:
            candidates.append((not exact, -similarity, candidate_provider != provider_id, candidate_provider, canonical))
    return [{'provider_id': provider, 'model': canonical}
            for _, _, _, provider, canonical in sorted(candidates)[:5]]


def validate_agent_image_model_selection(patch: dict, *, saved: dict | None = None) -> None:
    """Validate an explicit settings edit without rebinding or normalizing existing settings."""
    if not {'provider_id', 'model'}.intersection(patch):
        return
    saved = saved or {}
    provider_id = str(patch.get('provider_id', saved.get('provider_id')) or '').strip().lower()
    model = str(patch.get('model', saved.get('model')) or '').strip()
    if not model:
        return
    pairs = []
    for provider, canonical, caps in _agent_model_catalog_eligible_pairs():
        if (not provider_id or provider['id'] == provider_id) and core.checked_effective_image_model(provider, model) == canonical:
            return
        pairs.append((provider, canonical, caps))
    raise agent_error(400, 'INVALID_ARGUMENT', '所选模型没有匹配的可用生图路由。',
                      '调用 models.list 查看可用服务商与模型，选择后一并填写 provider_id 和 model。',
                      details={'near_matches': _agent_model_catalog_near_matches(pairs, provider_id, model)})
