"""Canvas image actions: resolve only declared routes and never infer an editable provider from a name."""

import json
import struct
from pathlib import Path

from PIL import Image

from app.media_types import webp_canvas_dimensions
from app.core import normalize_configured_image_capabilities
from firefly_generation import checked_image_models


def _action_models(provider):
    if provider and provider.get('enabled', True):
        models = checked_image_models(provider)
        capabilities = normalize_configured_image_capabilities(provider.get('image_model_capabilities'), models, provider)
        for model in models:
            yield model, capabilities.get(model, {})


def svg_model(provider):
    for model, capability in _action_models(provider):
        if capability.get('svg_layering') is True:
            return model
    raise ValueError('所选服务商未启用原生 2K 分层 SVG。')


def upscale_model(provider, target):
    for model, capability in _action_models(provider):
        if target in capability.get('upscale', ()):
            return model
    raise ValueError('所选服务商未启用该档位的 AI 放大。')


def upscale_plan(width, height, target):
    if target not in ('2k', '4k', '8k'):
        raise ValueError('AI 放大只支持 2K、4K 或 8K。')
    short, long = sorted((width, height))
    if short < 16 or long > 16384 or width * height > 8192**2 or long > short * 8:
        raise ValueError('AI 放大要求每边 16–16384 像素，面积不超过 8192²，宽高比在 1:8 到 8:1 之间。')
    # 8K 档按两个方向分别向上取整后的 32px 块数判断，不按图片的总面积近似。
    patches = ((width + 31) // 32) * ((height + 31) // 32)
    return ('2k', '8k') if target == '8k' and patches <= 2048 and long < 4096 else (target,)


def inspect_upscale_source(source, target):
    # 准入时检查项目文件，发送前再核对实际字节。两处必须按同一套尺寸及解码规则判定。
    try:
        if dimensions := webp_canvas_dimensions(source.read(30)):
            upscale_plan(*dimensions, target)
        source.seek(0)
        with Image.open(source, formats=('JPEG', 'PNG', 'WEBP')) as image:
            plan = upscale_plan(*image.size, target)
            if getattr(image, 'is_animated', False):
                raise ValueError('AI 放大只支持静态图片。')
            image.load()
            return plan, Image.MIME[image.format]
    except (OSError, SyntaxError, EOFError, IndexError, OverflowError, struct.error,
            Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise ValueError('AI 放大需要可解码的 PNG、JPEG 或 WebP 图片。') from exc


def upscale_steps(path, target):
    try:
        with Path(path).open('rb') as source:
            plan, _ = inspect_upscale_source(source, target)
            return plan
    except OSError as exc:
        raise ValueError('无法读取 AI 放大原图。') from exc


def matting_model(provider, count):
    kind = 'single' if count == 1 else 'multi'
    for model, capability in _action_models(provider):
        if capability.get('matting') == kind:
            return model
    channel = 'Runware 1K' if kind == 'single' else '原生 2K'
    raise ValueError(f'所选服务商未启用 {channel} 抠图通道。')


def grouped_image_action(parameters):
    # 空对象也代表已选中 SVG；预览和附件只能一起入库。
    return bool(parameters and (parameters.get('svg_layering') is not None or parameters.get('layer_split') or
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
