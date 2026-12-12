"""Encode bottom-to-top RGBA layers as a PSD without modifying the source images."""

from dataclasses import dataclass
from io import BytesIO

from PIL import Image
from psd_tools import PSDImage
from psd_tools.api.layers import PixelLayer
from psd_tools.constants import Compression

MAX_LAYERS = 32
MAX_TOTAL_PIXELS = 6 * 4096 * 4096


@dataclass(frozen=True)
class ExportLayer:
    name: str
    image: Image.Image
    left: int
    top: int
    opacity: int = 255
    visible: bool = True


def _crop_layer(layer: ExportLayer, canvas_size: tuple[int, int]) -> tuple[Image.Image, int, int]:
    # 画布外的非透明像素不能撑大 alpha 外接框；两次裁切的位移都要算进 PSD 坐标。
    image = layer.image
    x0, y0 = max(0, -layer.left), max(0, -layer.top)
    x1 = min(image.width, canvas_size[0] - layer.left)
    y1 = min(image.height, canvas_size[1] - layer.top)
    if x0 < x1 and y0 < y1:
        if (x0, y0, x1, y1) != (0, 0, *image.size):
            image = image.crop((x0, y0, x1, y1))
        box = image.getbbox(alpha_only=True)
        if box is not None:
            if box != (0, 0, *image.size):
                image = image.crop(box)
            return image, layer.left + x0 + box[0], layer.top + y0 + box[1]

    # 全透明层也占一个层序位置；1×1 透明像素避免写出零尺寸通道。
    return Image.new("RGBA", (1, 1)), 0, 0


def _add_layer(psd: PSDImage, preview: Image.Image, source: ExportLayer, index: int) -> None:
    image, left, top = _crop_layer(source, preview.size)
    # 1.27.0 的 frompil 直接写 MacRoman Pascal 名，中文会在保存时失败。
    # 真名通过 setter 写入 luni；旧读取器仍需可区分的 ASCII 回退名，而非问号。
    fallback = f"Layer {index}"
    layer = PixelLayer.frompil(
        image, psd, name=fallback, left=left, top=top, compression=Compression.RLE
    )
    layer.name = source.name
    layer._record.name = fallback
    layer.opacity = source.opacity
    layer.visible = source.visible

    if not source.visible or not source.opacity:
        return
    if source.opacity != 255:
        image = image.copy()
        image.putalpha(image.getchannel("A").point(lambda a: a * source.opacity // 255))
    preview.alpha_composite(image, (left, top))


def build_layered_psd(layers: list[ExportLayer], canvas_size: tuple[int, int]) -> bytes:
    if not 1 <= len(layers) <= MAX_LAYERS:
        raise ValueError("Invalid PSD layer count")
    # 单边超过 30000 时 psd-tools 会静默切换到 PSB，不再是所请求的 PSD。
    width, height = canvas_size
    if min(canvas_size) < 1 or max(canvas_size) > 30000 or width * height > MAX_TOTAL_PIXELS:
        raise ValueError("Invalid PSD canvas size")
    if sum(layer.image.width * layer.image.height for layer in layers) > MAX_TOTAL_PIXELS:
        raise ValueError("PSD layer pixel budget exceeded")
    if any(layer.image.mode != "RGBA" for layer in layers):
        raise ValueError("Expected RGBA layers")

    psd = PSDImage.new("RGBA", canvas_size, compression=Compression.RLE)
    # 1.27.0 新建 RGBA 文档不会标明合成透明度；必须在首层加入前启用负层数，
    # 否则读取器会忽略预览的 alpha。升级 1.28 时用合成图回读测试确认能否移除。
    psd._merged_alpha = True
    try:
        preview = Image.new("RGBA", canvas_size)
        for index, layer in enumerate(layers, 1):
            _add_layer(psd, preview, layer, index)

        # 1.27.0 没有设置合成预览的公开接口，不能让 save 再用浮点数组整图重算。
        # #718 以 Pillow 直读 RGBA 为准，不能预混白底；psd-tools 的 topil() 则会去白底。
        planes = [preview.getchannel(band).tobytes() for band in "RGBA"]
        del preview
        psd._record.image_data.set_data(planes, psd._record.header)
        del planes
        psd._updated = False
        with BytesIO() as output:
            psd.save(output)
            return output.getvalue()
    finally:
        # PSDImage 自引用；连续导出不能等循环 GC 才释放压缩通道。
        psd.clear()
        psd._record.image_data.data = b""
