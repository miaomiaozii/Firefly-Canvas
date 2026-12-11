"""Public image specification derived from the selected adapter, never the saved form."""

from math import gcd

from app.core import (
    effective_image_provider, effective_protocol, gemini_image_config, h3_image_model_display_names,
    is_codex_provider, is_gemini_cli_provider, is_minimax_provider, is_runninghub_provider,
    is_volcengine_provider, normalize_volcengine_size, parse_size_pair,
)
from app.services import generation, soon_h3_fal as h3
from app.services.providers import _soon_url_auto_provider
from firefly_generation import SOON_RUNWARE_NB3_MODEL, is_gemini_nb3_native_route


def agent_image_wire_fields(provider, model, size, quality, image_parameters, *, has_images=False, has_masks=False) -> dict | None:
    if not provider:
        return None
    if h3.matches(provider, model):
        fields = h3.wire_fields(size, image_parameters or {})
        dimensions = fields['image_size']
        return {'size': f"{dimensions['width']}x{dimensions['height']}", 'output_format': fields['output_format']}
    if h3.model_channel(model) == 'media':
        return None
    if str(model or '').strip().casefold() == SOON_RUNWARE_NB3_MODEL:
        from app.services import soon_runware
        if soon_runware.runware_nb3_matches(provider, model):
            return soon_runware.runware_nb3_wire_fields(size, image_parameters or {})
    provider = _soon_url_auto_provider(provider, model)
    if provider.get('id') == 'modelscope':
        width, height = parse_size_pair(size)
        return {'size': f'{width}x{height}'} if width and height else {}
    if (is_codex_provider(provider) or is_gemini_cli_provider(provider)
            or generation.is_comfyui_provider(provider) or is_runninghub_provider(provider)):
        return None
    if effective_protocol(provider, model) == 'gemini':
        image_config = gemini_image_config(size, image_parameters, model=model)
        fields = {'aspect_ratio': image_config['aspectRatio'], 'resolution': image_config['imageSize']}
        if is_gemini_nb3_native_route(provider, model) and (image_parameters or {}).get('output_format'):
            # Explicit JPEG selects the native default without sending a MIME hint.
            fields['output_format'] = generation._native_nb3_requested_format(image_parameters)
        return fields
    if is_volcengine_provider(provider):
        return {'size': normalize_volcengine_size(size, model, preserve_size=True, image_parameters=image_parameters)}
    if is_minimax_provider(provider):
        fields = generation.image_request_wire_spec(provider, model, size, quality, image_parameters, minimax=True)['fields']
        aspect_ratio = generation._minimax_aspect_ratio((image_parameters or {}).get('aspect_ratio'))
        return {**fields, **({'aspect_ratio': aspect_ratio} if aspect_ratio else {})}
    spec = generation.image_request_wire_spec(provider, model, size, quality, image_parameters,
                                              preserve_model=True, lock_model=True,
                                              has_images=has_images, has_masks=has_masks)
    if spec['mode'] == 'fal':
        return None  # A custom template is not proof that these settings bind any of its fields.
    return spec['fields']


def agent_image_preflight_spec(plan):
    if plan.wire_spec is not None:
        return {**plan.wire_spec, 'count': plan.request.count}
    request, payload = plan.request, plan.payload
    # Agent reference roles shape the prompt; the project adapter receives ordinary image records.
    fields = agent_image_wire_fields(
        plan.provider, plan.route.model, payload.size, payload.quality,
        {'width': request.width, 'height': request.height, 'aspect_ratio': request.aspect_ratio,
         'resolution': request.resolution, 'media_type': request.media_type, 'output_format': payload.output_format,
         'background': payload.background},
        has_images=bool(payload.reference_asset_ids),
    ) or {}
    size = fields.get('size') or None
    aspect_ratio = fields.get('aspect_ratio') or None
    if not aspect_ratio and isinstance(size, str):
        width, height = parse_size_pair(size)
        if width and height:
            divisor = gcd(width, height)
            aspect_ratio = f'{width // divisor}:{height // divisor}'
    spec = {'model': plan.route.model, 'provider': plan.route.provider_id,
            'size': size, 'aspect_ratio': aspect_ratio,
            'resolution': fields.get('image_size') or fields.get('resolution') or fields.get('area') or None,
            'quality': fields.get('quality') or None, 'output_format': fields.get('output_format') or None,
            'count': request.count}
    if fields.get('background') == 'transparent':
        from app.services import soon_runware
        # #712 Q3: opaque rows keep their pre-#712 keys; the confirmation card prices from the model spec itself.
        spec.update(background='transparent', background_estimated_usd=soon_runware.runware_nb3_background_prices())
    if plan.provider and h3.model_channel(plan.route.model):
        effective = effective_image_provider(plan.provider)
        if name := h3_image_model_display_names(effective).get(plan.route.model):
            spec['display_name'] = name
    return spec
