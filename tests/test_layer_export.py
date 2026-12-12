from io import BytesIO

import pytest
from PIL import Image, ImageChops
from psd_tools import PSDImage
from psd_tools.constants import Compression

from app.services.layer_export import ExportLayer, build_layered_psd


def test_reject_over_budget_and_non_psd_inputs_before_rendering(monkeypatch):
    tile = ExportLayer("图", Image.new("RGBA", (2, 2)), 0, 0)
    with pytest.raises(ValueError):
        build_layered_psd([tile] * 33, (2, 2))
    with pytest.raises(ValueError):
        build_layered_psd([tile], (30001, 1))
    with pytest.raises(ValueError):
        build_layered_psd([ExportLayer("图", tile.image.convert("RGB"), 0, 0)], (2, 2))
    monkeypatch.setattr("app.services.layer_export.MAX_TOTAL_PIXELS", 7)
    with pytest.raises(ValueError):
        build_layered_psd([tile, tile], (2, 2))


def _assert_composite(actual, expected):
    assert actual.mode == "RGBA"
    assert actual.size == expected.size
    assert actual.getextrema()[3][1] > 0
    diff = ImageChops.difference(actual, expected)
    assert max(high for _, high in diff.getextrema()) <= 2


def _assert_preview(data, expected):
    with Image.open(BytesIO(data)) as preview:
        _assert_composite(preview, expected)


def test_names_order_offsets_and_pixel_channels_round_trip():
    base = Image.new("RGBA", (9, 7), (10, 50, 80, 255))
    detail = Image.new("RGBA", (5, 5), (33, 44, 55, 0))
    detail.putpixel((1, 2), (3, 2, 1, 1))
    detail.putpixel((3, 3), (12, 160, 73, 198))
    layers = [
        ExportLayer("背景", base, 0, 0),
        ExportLayer("光晕🌙边缘", detail, 2, 1),
    ]
    data = build_layered_psd(layers, base.size)
    psd = PSDImage.open(BytesIO(data))
    assert psd.size == base.size
    assert [layer.name for layer in psd] == ["背景", "光晕🌙边缘"]
    assert [layer._record.name for layer in psd] == ["Layer 1", "Layer 2"]
    assert all(layer.visible and layer.opacity == 255 for layer in psd)
    assert all(channel.compression == Compression.RLE for layer in psd for channel in layer._channels)
    assert psd._record.image_data.compression == Compression.RLE
    assert psd[0].bbox == (0, 0, 9, 7)
    assert psd[0].topil().tobytes() == base.tobytes()
    assert psd[1].bbox == (3, 3, 6, 5)
    assert psd[1].topil().tobytes() == detail.crop((1, 2, 4, 4)).tobytes()

    expected = base.copy()
    expected.alpha_composite(detail, (2, 1))
    _assert_preview(data, expected)
    assert psd.topil().tobytes() == expected.tobytes()


def test_transparent_and_off_canvas_layers_keep_a_one_pixel_placeholder():
    transparent = Image.new("RGBA", (4, 3), (12, 34, 56, 0))
    outside = Image.new("RGBA", (3, 3), (100, 200, 30, 255))
    data = build_layered_psd([
        ExportLayer("空层", transparent, 0, 0),
        ExportLayer("空层", outside, -3, 1),
    ], transparent.size)
    psd = PSDImage.open(BytesIO(data))
    assert [layer.name for layer in psd] == ["空层", "空层"]
    for layer in psd:
        assert layer.bbox == (0, 0, 1, 1)
        assert layer.topil().getpixel((0, 0)) == (0, 0, 0, 0)
    with Image.open(BytesIO(data)) as preview:
        assert preview.getextrema()[3] == (0, 0)


def test_centered_larger_layer_is_clipped_before_alpha_bounds():
    base = Image.new("RGBA", (4, 3), (10, 20, 30, 255))
    large = Image.new("RGBA", (8, 7), (255, 10, 20, 255))
    large.paste((5, 6, 7, 0), (2, 2, 6, 5))
    large.putpixel((3, 3), (1, 2, 3, 128))
    large.putpixel((5, 4), (4, 5, 6, 255))
    original = large.tobytes()
    data = build_layered_psd([
        ExportLayer("底图", base, 0, 0),
        ExportLayer("大图", large, -2, -2),
    ], base.size)
    assert large.tobytes() == original
    psd = PSDImage.open(BytesIO(data))
    assert psd[1].bbox == (1, 1, 4, 3)
    assert psd[1].topil().tobytes() == large.crop((3, 3, 6, 5)).tobytes()
    _assert_preview(data, Image.alpha_composite(base, large.crop((2, 2, 6, 5))))


def test_translucent_preview_respects_opacity_and_visibility_without_changing_pixels():
    base = Image.new("RGBA", (4, 3), (35, 70, 115, 90))
    overlay = Image.new("RGBA", (2, 1), (250, 55, 35, 170))
    hidden = Image.new("RGBA", base.size, (255, 0, 0, 255))
    data = build_layered_psd([
        ExportLayer("底图", base, 0, 0),
        ExportLayer("半透明", overlay, 1, 1, opacity=150),
        ExportLayer("隐藏", hidden, 0, 0, visible=False),
    ], base.size)
    assert overlay.getextrema()[3] == (170, 170)
    expected = base.copy()
    expected.alpha_composite(Image.new("RGBA", (2, 1), (250, 55, 35, 100)), (1, 1))
    _assert_preview(data, expected)
    psd = PSDImage.open(BytesIO(data))
    assert psd[1].opacity == 150
    assert psd[1].topil().tobytes() == overlay.tobytes()
    assert not psd[2].visible
    assert psd[2].topil().tobytes() == hidden.tobytes()
    # psd-tools 1.27.0 的 topil() 会对 RGB 去白底，独立通道才是 Pillow 读到的原始预览。
    assert psd.topil().getchannel("A").tobytes() == expected.getchannel("A").tobytes()
    for index, band in enumerate(expected.split()):
        assert psd.topil(channel=index).tobytes() == band.tobytes()
    _assert_composite(psd.composite(ignore_preview=True), expected)
