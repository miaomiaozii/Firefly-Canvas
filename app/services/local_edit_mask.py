"""#704：局部编辑的「模型重绘（蒙版）」模式，固定走 soon 的 Runware 通道（ADR 0007）。

不经过可替换的 local_edit_adapter：那个入口有凭据时会换成百炼等不认蒙版的通道（ADR 0006）。
"""
from __future__ import annotations

import base64
import binascii
import io
import math
import struct
import sys
from dataclasses import dataclass

from PIL import Image, ImageChops, ImageOps

from firefly_generation import SOON_RUNWARE_NB3_MODEL
from local_edit import encode_png, resize_rgba

from .model_specs import load_specs

# 与 soon_runware 发送参考图的最长边一致；本地先缩好，适配器就不会再缩一次而让蒙版对不齐。
MAX_EDGE = 2048
CHANNEL_REQUIRED = '模型重绘（蒙版）需要已启用的 soon 官方平台（Runware 通道，Nano Banana 3），未提交模型'
_USER_MASK_MAX_EDGE = 16384
_USER_MASK_MAX_PIXELS = 150_000_000
_USER_MASK_FORMATS = ('PNG', 'JPEG', 'WEBP')
_BINARY_LUT = [0] * 128 + [255] * 128
# RESEARCH-1211 §D1.2/§G(7): an empirical, uncalibrated hint, not a validity check.
# Keep in sync with LOCAL_EDIT_MASK_SATURATION_THRESHOLD and LOCAL_EDIT_MASK_SATURATED_FRACTION in canvas-core.js.
_SATURATION_THRESHOLD = 0.50
_SATURATED_FRACTION = 0.10


@dataclass(frozen=True)
class NormalizedMask:
    binary: Image.Image
    gray: Image.Image
    stats: dict[str, object]


class _UserMaskValidationError(ValueError):
    pass


def _limits():
    return load_specs()['image_models'][SOON_RUNWARE_NB3_MODEL]['limits']


def mask_channel(providers):
    from .soon_runware import runware_nb3_matches

    for provider in providers or []:
        if provider.get('enabled', True) and runware_nb3_matches(provider, SOON_RUNWARE_NB3_MODEL):
            return provider
    raise ValueError(CHANNEL_REQUIRED)


def _check_user_mask_size(width, height):
    if max(width, height) > _USER_MASK_MAX_EDGE or width * height > _USER_MASK_MAX_PIXELS:
        raise _UserMaskValidationError(f'蒙版图片过大（{width}×{height}）；单边不能超过 16384 像素，总像素不能超过 1.5 亿。')


def _check_webp_canvas(header):
    # Pillow opens WebP with an animation decoder that can allocate the canvas at header time.
    chunk = header[12:16]
    if chunk == b'VP8X' and len(header) >= 30:
        _check_user_mask_size(1 + int.from_bytes(header[24:27], 'little'),
                              1 + int.from_bytes(header[27:30], 'little'))
    elif chunk == b'VP8L' and len(header) >= 25 and header[20] == 0x2f:
        bits = int.from_bytes(header[21:25], 'little')
        _check_user_mask_size(1 + (bits & 0x3fff), 1 + ((bits >> 14) & 0x3fff))
    elif chunk == b'VP8 ' and len(header) >= 30 and header[23:26] == b'\x9d\x01\x2a':
        width, height = struct.unpack_from('<HH', header, 26)
        _check_user_mask_size(width & 0x3fff, height & 0x3fff)


def _tiles(image):
    # Bound temporary band and RGB allocations independently of the decoded frame's size.
    step = max(1, 262144 // image.width)
    if image.height <= step:
        yield 0, image
    else:
        for top in range(0, image.height, step):
            yield top, image.crop((0, top, image.width, min(image.height, top + step)))


def _mask_planes(tile, has_alpha):
    if tile.mode.startswith('I;16'):
        raw = tile.tobytes()
        high_index = int(tile.mode != 'I;16B' and (tile.mode != 'I;16N' or sys.byteorder == 'little'))
        gray = Image.frombytes('L', tile.size, raw[high_index::2])
        if not has_alpha:
            return gray, None
        # A 16-bit PNG transparency key must match both bytes, not the reduced sample.
        key = tile.info['transparency']
        low = Image.frombytes('L', tile.size, raw[1 - high_index::2])
        alpha = ImageChops.lighter(gray.point(lambda px: 255 if px != key >> 8 else 0),
                                   low.point(lambda px: 255 if px != key & 255 else 0))
        return gray, alpha
    if tile.mode == 'LA':
        return tile.split()
    if not has_alpha and tile.mode in ('1', 'L'):
        return tile if tile.mode == 'L' else tile.convert('L'), None
    if has_alpha or tile.mode == 'P':
        rgba = tile if tile.mode == 'RGBA' else tile.convert('RGBA')
        return rgba, rgba.getchannel('A') if has_alpha else None
    return tile if tile.mode == 'RGB' else tile.convert('RGB'), None


def _auto_mask_channel(image):
    min_alpha = 255
    totals = [0] * 768
    for _, tile in _tiles(image):
        color, alpha = _mask_planes(tile, True)
        min_alpha = min(min_alpha, alpha.getextrema()[0])
        histogram = color.histogram(mask=alpha.point(_BINARY_LUT))
        for i, count in enumerate(histogram[:768]):
            totals[i] += count
    if min_alpha >= 250:
        return 'luma'
    opaque = sum(totals[:256])
    for start in (0, 256, 512):
        band = totals[start:start + 256]
        first = sum(level * count for level, count in enumerate(band))
        second = sum(level * level * count for level, count in enumerate(band))
        if opaque and opaque * second - first * first >= (12 * opaque) ** 2:
            return 'luma'
    return 'alpha'


def _saturated_count(color, opaque):
    r, g, b = color.split()[:3]
    low = ImageChops.darker(ImageChops.darker(r, g), b)
    high = ImageChops.lighter(ImageChops.lighter(r, g), b)
    # S > threshold iff high > low / (1 - threshold); use Pillow's channel math per tile.
    threshold = ImageChops.add(low, low, scale=2 * (1 - _SATURATION_THRESHOLD))
    excess = ImageChops.subtract(high, threshold)
    histogram = excess.histogram(mask=opaque)
    return sum(histogram[1:]), sum(histogram)


def _read_mask_gray(image, channel, invert):
    has_alpha = image.has_transparency_data
    if channel == 'auto':
        channel = _auto_mask_channel(image) if has_alpha else 'luma'
    elif channel == 'alpha' and not has_alpha:
        raise _UserMaskValidationError('连入的蒙版没有 Alpha 通道；请选择「自动」或「亮度」。')
    gray = Image.new('L', image.size)
    saturated = opaque = 0
    for top, tile in _tiles(image):
        color, alpha = _mask_planes(tile, has_alpha)
        if channel == 'alpha':
            level = alpha
        else:
            if color.mode != 'L':
                vivid, count = _saturated_count(color, alpha.point(_BINARY_LUT) if alpha is not None else None)
                saturated += vivid
                opaque += count
            if alpha is not None:
                # Round channels on black before computing Pillow's BT.601 luma; luma-first can alter the threshold.
                on_black = Image.new('L' if color.mode == 'L' else 'RGB', color.size)
                on_black.paste(color, (0, 0), alpha)
                color = on_black
            level = color if color.mode == 'L' else color.convert('L')
        gray.paste(ImageOps.invert(level) if invert else level, (0, top))
    return gray, channel, saturated > _SATURATED_FRACTION * opaque


def _align_mask(gray, size, fit):
    if gray.size == size:
        return gray
    width, height = size
    source_cross, target_cross = gray.width * height, width * gray.height
    if 100 * abs(source_cross - target_cross) <= target_cross:
        fit = 'stretch'
    bilinear = Image.Resampling.BILINEAR
    if fit == 'stretch':
        if width * gray.height > _USER_MASK_MAX_PIXELS and height < gray.height:
            # Avoid a huge horizontal-first temporary when rotating a very tall mask into a wide canvas.
            gray = gray.resize((gray.width, height), bilinear)
        return gray.resize(size, bilinear)
    if fit == 'contain':
        inner = ((width, max(1, round(width * gray.height / gray.width))) if source_cross > target_cross
                 else (max(1, round(height * gray.width / gray.height)), height))
        padded = Image.new('L', size)
        padded.paste(gray.resize(inner, bilinear), ((width - inner[0]) // 2, (height - inner[1]) // 2))
        return padded
    if fit == 'cover':
        return ImageOps.fit(gray, size, bilinear)
    sw, sh = gray.size
    raise ValueError(f'蒙版和原图比例不同（蒙版 {sw}×{sh} ≈ {sw / sh:.3f}，原图 {width}×{height} ≈ {width / height:.3f}）；'
                     '请在节点上选「对齐方式」（拉伸 / 适应 / 填充），或换一张同比例的蒙版。')


def normalize_user_mask(raw: bytes, size: tuple[int, int], *, channel: str, invert: bool, fit: str) -> NormalizedMask:
    if channel not in ('auto', 'luma', 'alpha'):
        raise ValueError('蒙版「通道」必须是自动、亮度或 Alpha。')
    if not isinstance(invert, bool):
        raise ValueError('蒙版「反相」必须是开或关。')
    if fit not in ('reject', 'stretch', 'contain', 'cover'):
        raise ValueError('蒙版「对齐方式」必须是拒绝、拉伸、适应或填充。')
    Image.init()
    header = raw[:32]
    format_name = '未知'
    try:
        for name in _USER_MASK_FORMATS:
            open_image, accept = Image.OPEN[name]
            accepted = accept(header) if accept is not None else False
            if accepted:
                format_name = name
                if isinstance(accepted, str):
                    raise OSError(accepted)
                if name == 'WEBP':
                    _check_webp_canvas(header)
                # Use the Pillow decoder selected by signature, but apply this entry point's own
                # size limit before load; Pillow's global threshold can reject before exposing dimensions.
                image = open_image(io.BytesIO(raw), '')
                break
        else:
            with Image.open(io.BytesIO(raw)) as unsupported:
                format_name = unsupported.format or format_name
            raise OSError('unsupported mask format')
        try:
            format_name = image.format or format_name
            if format_name not in _USER_MASK_FORMATS:
                raise OSError('unsupported mask format')
            _check_user_mask_size(*image.size)
            animated = getattr(image, 'n_frames', 1) > 1
            ImageOps.exif_transpose(image, in_place=True)
            source_size = image.size
            gray, actual, saturated = _read_mask_gray(image, channel, invert)
        finally:
            image.close()
    except _UserMaskValidationError:
        raise
    except (OSError, ValueError, SyntaxError, EOFError, IndexError, OverflowError, struct.error, Image.DecompressionBombError) as exc:
        raise ValueError(f'连入的蒙版无法读取（{format_name}）；请换成 PNG、JPEG 或 WebP 图片。') from exc
    gray = _align_mask(gray, size, fit)
    histogram = gray.histogram()
    white = sum(histogram[128:])
    if not white:
        raise ValueError('蒙版里没有白色区域（白色 = 要重绘的区域）；如果你的蒙版用黑色表示重绘，请打开「反相」。')
    binary = gray.point(_BINARY_LUT)
    area = gray.width * gray.height
    return NormalizedMask(binary, gray, {
        'channel': actual, 'source_size': list(source_size), 'white_pct': 100 * white / area,
        'soft': 100 * sum(histogram[1:255]) > 2 * area,
        'touches_all_sides': binary.getbbox() == (0, 0, *size),
        'animated': animated, 'saturated': saturated,
    })


def _brush_change_mask(value, size):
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


def prepare_mask_edit(source_image, selection, prompt, *, user_mask: bytes | NormalizedMask | None = None):
    """返回 (原图二值蒙版, 发送底图 PNG, 发送蒙版 PNG, 落盘选区)，连入蒙版时附加可选的软蒙版。"""
    if not isinstance(selection, dict) or selection.get('type') != 'mask':
        raise ValueError('模型重绘（蒙版）需要先在节点里画出蒙版')
    preserve_outside = selection.get('preserve_outside', True)
    if not isinstance(preserve_outside, bool):
        raise ValueError('「蒙版外保持原样」必须是开或关')
    if not 3 <= len(str(prompt or '')) <= 45000:
        raise ValueError('模型重绘（蒙版）的提示词长度须为 3–45000 个字符')
    saved = {'type': 'mask', 'preserve_outside': preserve_outside}
    soft = None
    if user_mask is None:
        change = _brush_change_mask(selection.get('mask'), source_image.size)
        if change.getextrema()[1] != 255:
            raise ValueError('蒙版至少要有一个白色像素（白色表示要重绘的区域）')
    else:
        options = selection.get('mask_source', {})
        if not isinstance(options, dict):
            raise ValueError('连入的蒙版设置无效')
        connected_only = options.get('connected_only', False)
        if not isinstance(connected_only, bool):
            raise ValueError('「只用连入的蒙版」必须是开或关')
        if isinstance(user_mask, bytes):
            asset_id = options.get('asset_id')
            if not isinstance(asset_id, str) or not asset_id:
                raise ValueError('连入的蒙版缺少图片资源')
            channel, invert, fit = options.get('channel', 'auto'), options.get('invert', False), options.get('fit', 'reject')
            user_mask = normalize_user_mask(user_mask, source_image.size, channel=channel, invert=invert, fit=fit)
            saved['mask_source'] = {'asset_id': asset_id, 'channel': channel, 'invert': invert,
                                    'fit': fit, 'connected_only': connected_only, 'stats': user_mask.stats}
        change = user_mask.binary
        soft = user_mask.gray if user_mask.stats['soft'] else None
        value = selection.get('mask')
        if not connected_only and value is not None:
            brush = _brush_change_mask(value, source_image.size)
            change = ImageChops.lighter(change, brush)
            if soft is not None:
                soft = ImageChops.lighter(soft, brush)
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
    prepared = change, encode_png(base), output.getvalue(), saved
    return prepared if user_mask is None else (*prepared, soft)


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
    from .local_edit_provider import local_edit_attempt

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
    return await download_mask_result(image)


async def download_mask_result(image):
    from .local_edit_provider import download_local_edit_result, local_edit_error

    value = image.get('value') if isinstance(image, dict) else image
    if isinstance(value, str) and value.lower().startswith('https://'):
        return await download_local_edit_result(value)
    raise local_edit_error('DAMAGED_IMAGE')
