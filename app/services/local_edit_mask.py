"""#704：局部编辑的「模型重绘（蒙版）」模式，固定走 soon 的 Runware 通道（ADR 0007）。

不经过可替换的 local_edit_adapter：那个入口有凭据时会换成百炼等不认蒙版的通道（ADR 0006）。
"""
from __future__ import annotations

import base64
import binascii
import io
import math

from PIL import Image

from firefly_generation import SOON_RUNWARE_NB3_MODEL
from local_edit import encode_png, resize_rgba

from .model_specs import load_specs

# 与 soon_runware 发送参考图的最长边一致；本地先缩好，适配器就不会再缩一次而让蒙版对不齐。
MAX_EDGE = 2048
CHANNEL_REQUIRED = '模型重绘（蒙版）需要已启用的 soon 官方平台（Runware 通道，Nano Banana 3），未提交模型'


def _limits():
    return load_specs()['image_models'][SOON_RUNWARE_NB3_MODEL]['limits']


def mask_channel(providers):
    from .soon_runware import runware_nb3_matches

    for provider in providers or []:
        if provider.get('enabled', True) and runware_nb3_matches(provider, SOON_RUNWARE_NB3_MODEL):
            return provider
    raise ValueError(CHANNEL_REQUIRED)


def _change_mask(value, size):
    if not isinstance(value, str) or not value.startswith('data:image/png;base64,'):
        raise ValueError('蒙版必须是 PNG 图片')
    try:
        raw = base64.b64decode(value.split(',', 1)[1], validate=True)
        with Image.open(io.BytesIO(raw)) as image:
            if image.format != 'PNG':
                raise ValueError('not png')
            rgba = image.convert('RGBA')
    except (ValueError, OSError, binascii.Error, Image.DecompressionBombError) as exc:
        raise ValueError('蒙版必须是 PNG 图片') from exc
    # 透明处按黑色（不改）处理；尺寸不同时用最近邻，避免插值出灰边。
    mask = Image.alpha_composite(Image.new('RGBA', rgba.size, (0, 0, 0, 255)), rgba).convert('L')
    if mask.size != tuple(size):
        mask = mask.resize(tuple(size), Image.Resampling.NEAREST)
    return mask.point(lambda level: 255 if level >= 128 else 0)


def prepare_mask_edit(source_image, selection, prompt):
    """返回 (原图尺寸的二值蒙版, 发送的底图 PNG, 发送的蒙版 PNG, 可落盘的选区)。全部校验都在准入前完成。"""
    if not isinstance(selection, dict) or selection.get('type') != 'mask':
        raise ValueError('模型重绘（蒙版）需要先在节点里画出蒙版')
    preserve_outside = selection.get('preserve_outside', True)
    if not isinstance(preserve_outside, bool):
        raise ValueError('「蒙版外保持原样」必须是开或关')
    if not 3 <= len(str(prompt or '')) <= 45000:
        raise ValueError('模型重绘（蒙版）的提示词长度须为 3–45000 个字符')
    change = _change_mask(selection.get('mask'), source_image.size)
    if change.getextrema()[1] != 255:
        raise ValueError('蒙版至少要有一个白色像素（白色表示要重绘的区域）')
    width, height = source_image.size
    scale = min(1.0, MAX_EDGE / max(width, height))
    sent = (max(1, round(width * scale)), max(1, round(height * scale)))
    limits = _limits()
    if not limits['min_pixels'] <= sent[0] * sent[1] <= limits['max_pixels']:
        raise ValueError(f'模型重绘（蒙版）的底图像素数须在 {limits["min_pixels"]}–{limits["max_pixels"]} 之间'
                         f'（发送尺寸 {sent[0]}×{sent[1]}）')
    base = source_image if sent == source_image.size else resize_rgba(source_image, sent)
    sent_mask = change if sent == change.size else change.resize(sent, Image.Resampling.NEAREST)
    if sent_mask.getextrema()[1] != 255:
        raise ValueError('蒙版区域太小，缩放到发送尺寸后没有白色像素')
    output = io.BytesIO()
    sent_mask.save(output, 'PNG')
    return change, encode_png(base), output.getvalue(), {'type': 'mask', 'preserve_outside': preserve_outside}


def mask_geometry(sent_size, resolution):
    """按底图比例取尺寸表里最接近的一档；Runware 只接受固定尺寸。"""
    table = load_specs()['image_models'][SOON_RUNWARE_NB3_MODEL]['size_table']
    tier = str(resolution or '').strip().lower()
    tier = tier if tier in table else '1k'
    target = math.log(sent_size[0] / sent_size[1])

    def distance(ratio):
        left, right = (float(part) for part in ratio.split(':'))
        return abs(math.log(left / right) - target)

    ratio = min(table[tier], key=distance)
    return table[tier][ratio], ratio, tier


def _runware_png_data_url(raw):
    return 'data:image/png;base64,' + base64.b64encode(raw).decode('ascii')


async def runware_mask_local_edit(request):
    from . import generation, soon_runware
    from .local_edit_provider import download_local_edit_result, local_edit_attempt, local_edit_error

    with Image.open(io.BytesIO(request['image'])) as base:
        sent_size = base.size
    size, ratio, tier = mask_geometry(sent_size, request.get('resolution'))
    references = [
        {'url': _runware_png_data_url(request['image']), 'kind': 'image', 'name': 'local-edit-base.png'},
        {'url': _runware_png_data_url(request['mask']), 'kind': 'image', 'name': 'local-edit-mask.png', 'role': 'mask'},
    ]
    token = generation.IMAGE_POLL_RECEIPT.set(request['upstream_checkpoint'])
    try:
        with local_edit_attempt():
            image, _ = await soon_runware.runware_nb3_generate(
                request['prompt'], size, SOON_RUNWARE_NB3_MODEL, references, request['provider'],
                {'aspect_ratio': ratio, 'resolution': tier}, None)
    finally:
        generation.IMAGE_POLL_RECEIPT.reset(token)
    value = image.get('value') if isinstance(image, dict) else image
    if isinstance(value, str) and value.lower().startswith('https://'):
        return await download_local_edit_result(value)
    raise local_edit_error('DAMAGED_IMAGE')
