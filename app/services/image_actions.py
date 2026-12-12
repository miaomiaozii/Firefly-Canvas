"""Canvas image actions: resolve only declared routes and never infer an editable provider from a name."""

import json

from app.core import normalize_configured_image_capabilities
from firefly_generation import checked_image_models


def matting_model(provider, count):
    kind = 'single' if count == 1 else 'multi'
    if provider and provider.get('enabled', True):
        models = checked_image_models(provider)
        capabilities = normalize_configured_image_capabilities(provider.get('image_model_capabilities'), models, provider)
        for model in models:
            if capabilities.get(model, {}).get('matting') == kind:
                return model
    channel = 'Runware 1K' if kind == 'single' else '原生 2K'
    raise ValueError(f'所选服务商未启用 {channel} 抠图通道。')


def grouped_image_action(parameters):
    return bool(parameters and (parameters.get('layer_split') or
                len((parameters.get('matting') or {}).get('objects', ())) > 1))


def matting_prompt(options):
    labels = json.dumps(options.objects, ensure_ascii=False)
    placement = ('Keep each object at its exact original position and size.' if options.placement == 'original'
                 else 'Center each object on its own canvas without cropping it.')
    return (
        f'Isolate these {len(options.objects)} objects from the reference image, in order: {labels}. '
        'Return one transparent RGBA PNG per object. Remove everything else, including the background. '
        'Preserve the original appearance and full canvas aspect ratio. Do not add text, a grid, or a collage. '
        + placement
    )
