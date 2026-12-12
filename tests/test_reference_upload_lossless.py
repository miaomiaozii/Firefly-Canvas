"""参考图上传前转无损 WebP：像素必须和源图一致，同一文件第二次直接命中缓存。

接住 tests/reference_image_performance.py 离线部分的断言（#716）：那个脚本默认读用户项目库里的真图，没进门禁。
"""

import math
from io import BytesIO

from PIL import Image, ImageChops

from app.services import generation


def _write_png(path, mode):
    # 正弦纹理：无损 WebP 明显比 PNG 小，才会走换格式分支；纯渐变 WebP 反而更大，只会回退原图。
    width, height = 480, 206
    image = Image.new(mode, (width, height))
    pixels = image.load()
    for y in range(height):
        for x in range(width):
            rgb = tuple(int(127 + 120 * math.sin(v)) for v in (x / 9, y / 7, (x + y) / 13))
            pixels[x, y] = rgb + (int(127 + 120 * math.sin(x / 37)),) if mode == "RGBA" else rgb
    image.save(path, "PNG")
    return image


def _decoded(payload, mode):
    with Image.open(BytesIO(payload)) as decoded:
        decoded.load()
        return decoded.convert(mode)


def test_lossless_upload_keeps_every_pixel_and_reuses_the_cache(tmp_path):
    for mode in ("RGB", "RGBA"):
        source = tmp_path / f"reference-{mode}.png"
        image = _write_png(source, mode)
        generation._lossless_webp_reference_upload.cache_clear()

        filename, payload, mime_type = generation._openai_edit_reference_upload(str(source), True)
        cached = generation._openai_edit_reference_upload(str(source), True)

        assert mime_type == "image/webp" and filename.endswith(".webp"), (mode, filename, mime_type)
        assert len(payload) < source.stat().st_size, mode
        decoded = _decoded(payload, mode)
        assert decoded.size == image.size, mode
        assert ImageChops.difference(image, decoded).getbbox() is None, mode
        assert cached[1] is payload, mode
        assert generation._lossless_webp_reference_upload.cache_info().hits >= 1, mode


def test_upload_without_optimisation_sends_the_original_bytes(tmp_path):
    source = tmp_path / "reference.png"
    _write_png(source, "RGB")
    filename, payload, mime_type = generation._openai_edit_reference_upload(str(source), False)
    assert (filename, payload, mime_type) == ("reference.png", source.read_bytes(), "image/png")
