from io import BytesIO

import pytest
from PIL import Image

from app.services.layer_split import build_layer_split_prompt, normalize_layers


def _encoded_layer(image, fmt="PNG", **options):
    stream = BytesIO()
    image.save(stream, format=fmt, **options)
    return stream.getvalue()


def test_prompt_requests_separate_aligned_layers_named_bottom_to_top():
    prompt = build_layer_split_prompt(4, [" ", "  狐狸 ", "\t", "标题"]).lower()

    assert "4 layers" in prompt and "bottom to top" in prompt
    assert prompt.index("背景") < prompt.index("狐狸") < prompt.index("图层 2") < prompt.index("标题")
    assert "original position" in prompt and "original size" in prompt
    assert "full canvas" in prompt and "transparent" in prompt


@pytest.mark.parametrize(
    "requested, returned",
    [
        (["", "  狐狸 ", "标题", "徽章"], ["背景", "狐狸", "标题"]),
        ([" 天空 ", "\t", "徽章"], ["天空", "图层 1", "徽章", "图层 3"]),
    ],
)
def test_normalization_preserves_occurrences_not_requested_count_and_keeps_jpeg_when_repair_off(requested, returned):
    background = _encoded_layer(Image.new("RGB", (128, 96), (33, 117, 239)), "JPEG")
    transparent = _encoded_layer(Image.new("RGBA", (128, 96), (17, 18, 19, 0)))
    images = [background] + [transparent] * (len(returned) - 1)

    layers = normalize_layers(images, b"", repair_background=False, names=requested)

    assert [layer.layer_index for layer in layers] == list(range(len(returned)))
    assert [layer.name for layer in layers] == returned
    assert [layer.has_alpha for layer in layers] == [False] + [True] * (len(returned) - 1)
    for layer, raw in zip(layers, images):
        with Image.open(BytesIO(layer.content)) as actual, Image.open(BytesIO(raw)) as expected:
            assert (actual.format, actual.mode) == ("PNG", "RGBA")
            assert actual.size == (layer.width, layer.height) == (128, 96)
            assert actual.tobytes() == expected.convert("RGBA").tobytes()


def test_background_sets_the_canvas_and_is_always_opaque():
    background = _encoded_layer(Image.new("RGBA", (160, 96), (21, 35, 73, 0)))
    opaque = _encoded_layer(Image.new("RGB", (64, 64), (42, 43, 44)), "WEBP", lossless=True)
    translucent = _encoded_layer(Image.new("LA", (80, 128), (75, 127)))

    layers = normalize_layers([background, opaque, translucent], opaque, repair_background=False)

    assert [layer.name for layer in layers] == ["背景", "图层 1", "图层 2"]
    assert [layer.has_alpha for layer in layers] == [False, False, True]
    colors = [(21, 35, 73, 255), (42, 43, 44, 255), (75, 75, 75, 127)]
    for layer, color in zip(layers, colors):
        with Image.open(BytesIO(layer.content)) as rgba:
            assert rgba.mode == "RGBA"
            assert rgba.size == (layer.width, layer.height) == (160, 96)
            assert rgba.getcolors() == [(160 * 96, color)]


def test_repair_uses_all_alpha_footprints_feathers_inward_and_matches_source_elsewhere():
    size = (256, 192)
    source = _encoded_layer(Image.new("RGBA", (128, 96), (235, 51, 77, 53)))
    background = _encoded_layer(Image.new("RGB", size, (12, 35, 48)))
    left = Image.new("RGBA", size)
    right = Image.new("RGBA", size)
    left.paste((128, 90, 12, 255), (24, 24, 88, 88))
    right.paste((21, 61, 101, 128), (134, 70, 210, 146))

    layers = normalize_layers([background, _encoded_layer(left), _encoded_layer(right)], source)

    assert not layers[0].has_alpha
    with Image.open(BytesIO(layers[0].content)) as repaired:
        assert repaired.getchannel("A").getextrema() == (255, 255)
        assert repaired.getpixel((56, 56)) == repaired.getpixel((172, 108)) == (12, 35, 48, 255)
        # 1% of the short side rounds to 2 px. Not even the feather may cross that boundary.
        assert 12 < repaired.getpixel((22, 56))[0] < 235
        assert 12 < repaired.getpixel((211, 108))[0] < 235
        repaired.paste((235, 51, 77, 255), (22, 22, 90, 90))
        repaired.paste((235, 51, 77, 255), (132, 68, 212, 148))
        assert repaired.getcolors() == [(256 * 192, (235, 51, 77, 255))]
    with Image.open(BytesIO(layers[2].content)) as foreground:
        assert foreground.tobytes() == right.tobytes()


@pytest.mark.parametrize("case", ["empty", "bad-source", "bad-background", "bad-foreground", "too-many"])
def test_invalid_image_batches_fail_as_a_whole(case):
    raw = _encoded_layer(Image.new("RGB", (64, 64)))
    images, source = {
        "empty": ([], raw),
        "bad-source": ([raw, raw], b"not an image"),
        "bad-background": ([b"", raw], raw),
        "bad-foreground": ([raw, raw, b"<html>error</html>"], raw),
        "too-many": ([raw] * 33, raw),
    }[case]
    with pytest.raises(ValueError):
        normalize_layers(images, source)


def test_faint_alpha_noise_expands_neither_the_foreground_bounds_nor_the_repair_mask():
    size = (192, 192)
    background = _encoded_layer(Image.new("RGB", size, "black"))
    source = _encoded_layer(Image.new("RGB", size, "white"))
    subject = Image.new("RGBA", size)
    subject.paste((70, 80, 90, 255), (80, 80, 112, 112))
    subject.putpixel((79, 90), (11, 22, 33, 3))
    subject.putpixel((112, 90), (33, 22, 11, 129))
    noisy = subject.copy()
    noisy.putpixel((3, 3), (0, 0, 0, 1))
    noisy.putpixel((188, 188), (0, 0, 0, 2))

    repaired, layer = normalize_layers([background, _encoded_layer(noisy)], source)

    with Image.open(BytesIO(layer.content)) as result:
        assert result.getchannel("A").getbbox() == (79, 80, 113, 112)
        assert result.tobytes() == subject.tobytes()
    clean, _ = normalize_layers([background, _encoded_layer(subject)], source)
    assert repaired.content == clean.content
    with Image.open(BytesIO(repaired.content)) as result:
        assert result.getpixel((79, 90)) == (0, 0, 0, 255)


def test_feather_does_not_put_a_thin_foreground_back_into_the_background():
    source = Image.new("RGB", (100, 100), "white")
    source.putpixel((50, 50), (255, 0, 0))
    spot = Image.new("RGBA", source.size)
    spot.putpixel((50, 50), (255, 0, 0, 255))
    background = _encoded_layer(Image.new("RGB", source.size, "black"))

    layers = normalize_layers([background, _encoded_layer(spot)], _encoded_layer(source))

    with Image.open(BytesIO(layers[0].content)) as repaired:
        assert repaired.getpixel((50, 50)) == (0, 0, 0, 255)
        assert repaired.getpixel((52, 50)) == (255, 255, 255, 255)
