"""Prompt and local pixel normalization for native image layer splitting (#721)."""
from __future__ import annotations

import json
import struct
from collections.abc import Sequence
from dataclasses import dataclass, field
from io import BytesIO

from PIL import Image, ImageChops, ImageFilter, ImageOps

from app.media_types import webp_canvas_dimensions
from local_edit import composite_model_mask, encode_png, resize_rgba

# Budget the aligned output too: a tiny compressed foreground can become a full 2K PNG.
_MAX_LAYER_PIXELS = 2 * 2048**2
_MAX_BATCH_PIXELS = 12 * 2048**2
_MAX_SOURCE_PIXELS = 24_000_000
_COVERED = (0,) + (255,) * 255
# #721：实测远离主体的噪点只有 1–2。前景导出和背景修复要共用清理后的轮廓，保留从 3 开始的软边。
_FOREGROUND_ALPHA = (0, 0, 0, *range(3, 256))


@dataclass(frozen=True)
class SplitLayer:
    layer_index: int
    name: str
    content: bytes = field(repr=False)
    width: int
    height: int
    has_alpha: bool


def _layer_name(index: int, names: Sequence[str]) -> str:
    name = names[index].strip() if index < len(names) else ""
    return name or ("背景" if index == 0 else f"图层 {index}")


def build_layer_split_prompt(count: int, names: Sequence[str]) -> str:
    labels = "\n".join(
        f"Layer {i}: {json.dumps(_layer_name(i, names), ensure_ascii=False)}"
        for i in range(count)
    )
    return (
        f"Separate the input image into exactly {count} layers. Return one image per layer, "
        "in this order from bottom to top:\n"
        f"{labels}\n"
        "Layer 0 must be the complete opaque background with the hidden areas filled in. "
        "For each foreground layer, return an RGBA PNG with a transparent background. "
        "Use the full canvas of the input image for every layer. Keep each element at its "
        "original position and original size so that stacking the layers recreates the input. "
        "Do not crop, recenter, add labels, or combine layers into a single image."
    )


def _check_size(width: int, height: int, limit: int) -> None:
    if max(width, height) > 8192 or width * height > limit:
        raise ValueError("图层拆分图片尺寸过大")


def _decode_split_image(raw: bytes, *, source: bool = False) -> Image.Image:
    if not isinstance(raw, bytes) or not 0 < len(raw) <= 64 * 1024**2:
        raise ValueError("图层拆分需要非空且不超过 64 MiB 的图片")
    limit = _MAX_SOURCE_PIXELS if source else _MAX_LAYER_PIXELS
    if dimensions := webp_canvas_dimensions(raw):
        _check_size(*dimensions, limit)
    try:
        with Image.open(BytesIO(raw), formats=("JPEG", "PNG", "WEBP", "GIF")) as image:
            _check_size(image.width, image.height, limit)
            if getattr(image, "is_animated", False):
                raise ValueError("图层拆分仅支持静态图片")
            ImageOps.exif_transpose(image, in_place=True)
            return image.convert("RGB" if source else "RGBA")
    except (OSError, SyntaxError, EOFError, IndexError, OverflowError, struct.error,
            Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise ValueError("图层拆分图片无法解码") from exc


def split_source_size(raw: bytes) -> tuple[int, int]:
    # A source that cannot be decoded for background repair must fail before the paid POST.
    with _decode_split_image(raw, source=True) as image:
        return image.size


def _layer(index: int, names: Sequence[str], image: Image.Image) -> SplitLayer:
    return SplitLayer(
        index, _layer_name(index, names), encode_png(image), image.width, image.height,
        image.getchannel("A").getextrema()[0] < 255,
    )


def _dilated_mask(mask: Image.Image) -> Image.Image:
    radius = max(1, round(min(mask.size) * 0.01))
    # Threshold each axis separately: even one covered pixel contributes >=1 for
    # these canvas sizes, without a quadratic MaxFilter window or alpha averaging.
    for axes in ((radius, 0), (0, radius)):
        mask = mask.filter(ImageFilter.BoxBlur(axes)).point(_COVERED)
    return mask


def normalize_layers(
    images: list[bytes], source_bytes: bytes, *, repair_background: bool = True, names: Sequence[str] = (),
    objects_only: bool = False,
) -> list[SplitLayer]:
    if not 1 <= len(images) <= 32:
        raise ValueError("图层拆分结果必须包含 1 至 32 张图片")
    background = _decode_split_image(images[0])
    if background.width * background.height * len(images) > _MAX_BATCH_PIXELS:
        raise ValueError("图层拆分结果总像素过多")
    # 抠图的第一个结果也是前景；补背景或强制不透明都会丢失该物体的轮廓。
    if not objects_only:
        background.putalpha(255)
    alpha = Image.new("L", background.size) if repair_background and not objects_only else None
    layers = []
    for index, raw in enumerate(images[1:], 1):
        image = _decode_split_image(raw)
        if image.size != background.size:
            image = resize_rgba(image, background.size)
        if not objects_only:
            foreground = image.getchannel("A").point(_FOREGROUND_ALPHA)
            image.putalpha(foreground)
            if alpha is not None:
                alpha = ImageChops.lighter(alpha, foreground)
        layers.append(_layer(index, names, image))

    if alpha is not None:
        source = _decode_split_image(source_bytes, source=True)
        if source.size != background.size:
            source = source.resize(background.size, Image.Resampling.LANCZOS)
        covered = alpha.point(_COVERED)
        repaired = composite_model_mask(source, background, _dilated_mask(covered), feather_radius=8)
        # For narrow details the feather can reach through the dilation and copy the subject back.
        repaired.paste(background, mask=covered)
        background = repaired
    return [_layer(0, names, background), *layers]
