"""#717: connected-mask normalization, model input, and byte-exact local compositing."""
import base64
import io
import struct
import zlib

import pytest
from PIL import Image, ImageDraw, PngImagePlugin, WebPImagePlugin

from app.services import local_edit_mask
from local_edit import composite_model_mask


def _encode_717(image, fmt='PNG', **kwargs):
    output = io.BytesIO()
    image.save(output, fmt, **kwargs)
    return output.getvalue()


def _normalize_717(raw, size, *, channel='auto', invert=False, fit='reject'):
    return local_edit_mask.normalize_user_mask(raw, size, channel=channel, invert=invert, fit=fit)


def _row_717(mode, pixels):
    image = Image.new(mode, (len(pixels), 1))
    image.putdata(pixels)
    return image


def _palette_mask():
    pixels = _row_717('P', [0, 1, 2, 3])
    pixels.putpalette([255, 255, 255, 0, 0, 0, 255, 255, 255, 255, 255, 255])
    pixels.info['transparency'] = bytes((0, 255, 255, 128))
    return pixels


@pytest.mark.parametrize('make,options,actual,gray', [
    (lambda: _row_717('RGBA', [(0, 0, 0, a) for a in (0, 127, 128, 255)]), {}, 'alpha', [0, 127, 128, 255]),
    (lambda: _row_717('RGBA', [(190, 45, 130, a) for a in (0, 127, 128, 255)]), {}, 'alpha', [0, 127, 128, 255]),
    (lambda: _row_717('RGBA', [(255, 255, 255, 0), (0, 0, 0, 255), (255, 255, 255, 255), (255, 255, 255, 63)]),
     {}, 'luma', [0, 0, 255, 63]),
    (lambda: _row_717('RGBA', [(255, 255, 255, 0), (0, 0, 0, 255), (255, 255, 255, 127), (255, 255, 255, 128)]),
     {'channel': 'alpha'}, 'alpha', [0, 255, 127, 128]),
    (lambda: _row_717('LA', [(255, 0), (255, 128), (255, 255), (255, 249)]), {'channel': 'luma'}, 'luma', [0, 128, 255, 249]),
    (lambda: _row_717('LA', [(255, 250), (255, 255)]), {}, 'luma', [250, 255]),
    (lambda: Image.frombytes('I;16', (4, 1), struct.pack('<4H', 255, 32767, 32768, 65535)),
     {}, 'luma', [0, 127, 128, 255]),
    (_palette_mask, {}, 'luma', [0, 0, 255, 128]),
    (lambda: _row_717('RGB', [(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 255)]),
     {}, 'luma', [76, 150, 29, 255]),
    (lambda: _row_717('L', [0, 127, 128, 255]), {'invert': True}, 'luma', [255, 128, 127, 0]),
], ids=['black-alpha', 'solid-colored-alpha', 'bw-transparent', 'explicit-alpha', 'explicit-luma',
        'alpha-min-250', 'gray16', 'palette-trns', 'rgb-601', 'invert'])
def test_717_normalizes_connected_mask_channels(make, options, actual, gray):
    image = make()
    mask = _normalize_717(_encode_717(image), image.size, **options)
    expected = bytes(255 if px >= 128 else 0 for px in gray)
    assert mask.gray.mode == mask.binary.mode == 'L'
    assert mask.gray.tobytes() == bytes(gray) and mask.binary.tobytes() == expected
    assert mask.stats['channel'] == actual
    assert mask.stats['white_pct'] == 100 * expected.count(255) / len(gray)


@pytest.mark.parametrize('difference,expected', [(22, 'alpha'), (24, 'luma')])
def test_717_auto_stddev_strict_cutoff_uses_only_opaque_pixels(difference, expected):
    image = _row_717('RGBA', [(0, 0, 0, 127), (200, 200, 200, 255), (200 - difference, 200, 200, 255)])
    assert _normalize_717(_encode_717(image), image.size).stats['channel'] == expected


def test_717_auto_alpha_with_no_opaque_pixels_can_be_inverted():
    image = _row_717('RGBA', [(255, 0, 255, 0), (0, 255, 0, 127)])
    mask = _normalize_717(_encode_717(image), image.size, invert=True)
    assert mask.stats['channel'] == 'alpha' and mask.gray.tobytes() == bytes((255, 128))


def test_717_16bit_transparent_key_is_compared_before_reducing_precision():
    image = Image.frombytes('I;16', (3, 1), struct.pack('<3H', 32767, 32768, 32769))
    mask = _normalize_717(_encode_717(image, transparency=32768), image.size, channel='luma')
    assert mask.gray.tobytes() == bytes((127, 0, 128))


def test_717_alpha_without_alpha_fails_preflight():
    raw = _encode_717(Image.new('RGB', (2, 1), 'white'))
    with pytest.raises(ValueError, match='Alpha.*自动.*亮度'):
        _normalize_717(raw, (2, 1), channel='alpha')


@pytest.mark.parametrize('saturated,expected', [(1, False), (2, True)])
def test_717_saturation_uses_effective_opaque_denominator_and_strict_cutoff(saturated, expected):
    pixels = [(255, 127, 127, 128)] * saturated + [(254, 127, 127, 255)] * (10 - saturated)
    pixels += [(255, 0, 0, 127)] * 20
    image = _row_717('RGBA', pixels)
    assert _normalize_717(_encode_717(image), image.size, channel='luma').stats['saturated'] is expected


def test_717_same_ratio_bilinear_is_applied_before_threshold():
    image = Image.new('L', (2, 2), 0)
    image.paste(255, (1, 0, 2, 2))
    mask = _normalize_717(_encode_717(image), (4, 4))
    assert mask.gray.tobytes() == bytes([0, 64, 191, 255] * 4)
    assert mask.binary.tobytes() == bytes([0, 0, 255, 255] * 4)
    assert mask.stats['soft'] and not mask.stats['touches_all_sides']
    assert mask.stats['source_size'] == [2, 2]


def test_717_bilinear_downsampling_uses_pillow_scaled_filter_support():
    image = Image.new('L', (4, 2))
    image.paste(255, (1, 0, 3, 2))
    mask = _normalize_717(_encode_717(image), (2, 1))
    assert mask.gray.tobytes() == bytes((146, 146))


@pytest.mark.parametrize('gray,expected', [(2, False), (3, True)])
def test_717_soft_threshold_is_strictly_more_than_two_percent(gray, expected):
    image = _row_717('L', [255] + [127] * gray + [0] * (99 - gray))
    assert _normalize_717(_encode_717(image), image.size).stats['soft'] is expected


def test_717_relative_aspect_error_includes_exactly_one_percent():
    image = Image.new('L', (101, 100), 255)
    mask = _normalize_717(_encode_717(image), (100, 100))
    assert mask.binary.getextrema() == (255, 255)
    with pytest.raises(ValueError, match='蒙版 101×100.*原图 99×100.*对齐方式'):
        _normalize_717(_encode_717(image), (99, 100))


@pytest.mark.parametrize('fit,rows', [
    ('stretch', [[0, 128, 255]] * 3),
    ('contain', [[0, 128, 255], [0, 128, 255], [0, 0, 0]]),
    ('cover', [[43, 128, 212]] * 3),
])
def test_717_aspect_fit_stays_centered_and_contain_pads_after_invert(fit, rows):
    image = _row_717('L', [255, 0])
    mask = _normalize_717(_encode_717(image), (3, 3), invert=True, fit=fit)
    assert mask.gray.tobytes() == bytes(value for row in rows for value in row)
    assert mask.binary.tobytes() == bytes(255 if value >= 128 else 0 for row in rows for value in row)


def test_717_exif_applies_before_size_check_and_alignment():
    image = _row_717('L', [0, 255])
    orientation = Image.Exif()
    orientation[274] = 6
    mask = _normalize_717(_encode_717(image, exif=orientation), (1, 2))
    assert mask.stats['source_size'] == [1, 2]
    assert mask.binary.tobytes() == bytes([0, 255])


@pytest.mark.parametrize('fmt', ['JPEG', 'WEBP'])
def test_717_decodes_supported_format_without_mime_hint(fmt):
    image = Image.new('RGB', (32, 16), 'black')
    image.paste('white', (16, 0, 32, 16))
    mask = _normalize_717(_encode_717(image, fmt), image.size)
    assert mask.binary.tobytes() == (bytes(16) + bytes([255] * 16)) * 16
    assert not mask.stats['animated']


@pytest.mark.parametrize('fmt', ['PNG', 'WEBP'])
def test_717_animated_mask_uses_only_first_frame(fmt):
    first = _row_717('L', [0, 255, 255]).convert('RGBA')
    second = _row_717('L', [255, 0, 0]).convert('RGBA')
    options = {'lossless': True} if fmt == 'WEBP' else {}
    raw = _encode_717(first, fmt, save_all=True, append_images=[second], duration=50, **options)
    mask = _normalize_717(raw, first.size)
    assert mask.binary.tobytes() == bytes([0, 255, 255])
    assert mask.stats['animated']


@pytest.mark.parametrize('raw,fmt', [(b'not an image', '未知'), (_encode_717(Image.new('L', (1, 1)), 'GIF'), 'GIF')])
def test_717_rejects_bad_or_unsupported_format(raw, fmt):
    with pytest.raises(ValueError, match=f'无法读取（{fmt}）.*PNG、JPEG 或 WebP'):
        _normalize_717(raw, (1, 1))


def _png_header(width, height):
    def chunk(kind, data):
        content = kind + data
        return struct.pack('>I', len(data)) + content + struct.pack('>I', zlib.crc32(content))

    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 0, 0, 0, 0))
            + chunk(b'IDAT', b'') + chunk(b'IEND', b''))


@pytest.mark.parametrize('width,height', [(16385, 1), (15000, 10001), (20000, 20000)])
def test_717_oversize_rejected_before_decoding(monkeypatch, width, height):
    def cannot_decode(_self):
        pytest.fail('oversize image reached pixel decoding')

    monkeypatch.setattr(PngImagePlugin.PngImageFile, 'load', cannot_decode)
    with pytest.raises(ValueError, match=f'蒙版图片过大（{width}×{height}）.*16384'):
        _normalize_717(_png_header(width, height), (1, 1))


def test_717_oversize_webp_canvas_rejected_before_libwebp_can_allocate(monkeypatch):
    def cannot_open(_self):
        pytest.fail('oversize WebP canvas reached libwebp')

    monkeypatch.setattr(WebPImagePlugin.WebPImageFile, '_open', cannot_open)
    payload = b'\0' * 4 + (20000 - 1).to_bytes(3, 'little') + (20 - 1).to_bytes(3, 'little')
    raw = b'RIFF' + struct.pack('<I', 22) + b'WEBPVP8X' + struct.pack('<I', 10) + payload
    with pytest.raises(ValueError, match='蒙版图片过大（20000×20）'):
        _normalize_717(raw, (1, 1))


def test_717_empty_threshold_rejected_and_full_white_allowed():
    image = Image.new('L', (2, 2), 0)
    with pytest.raises(ValueError, match='蒙版里没有白色区域.*反相'):
        _normalize_717(_encode_717(image), image.size)
    mask = _normalize_717(_encode_717(image), image.size, invert=True)
    assert mask.stats['white_pct'] == 100
    assert mask.stats['touches_all_sides'] and not mask.stats['soft']
    assert mask.binary.tobytes() == bytes([255] * 4)


def test_717_white_touching_all_sides_does_not_require_connected_pixels():
    image = Image.new('L', (5, 5))
    for point in ((2, 0), (0, 2), (4, 2), (2, 4)):
        image.putpixel(point, 255)
    mask = _normalize_717(_encode_717(image), image.size)
    assert mask.stats['touches_all_sides'] and mask.stats['white_pct'] == 16.0


def _data_url_717(image):
    return 'data:image/png;base64,' + base64.b64encode(_encode_717(image)).decode('ascii')


@pytest.mark.parametrize('connected_only', [False, True])
@pytest.mark.parametrize('with_brush', [False, True])
def test_717_prepare_unions_binary_and_soft_or_skips_brush(connected_only, with_brush):
    size = (1024, 1024)
    source = Image.new('RGBA', size, (15, 25, 35, 0))
    gray = Image.new('L', size, 0)
    ImageDraw.Draw(gray).rectangle((1, 1, 400, 400), fill=64)
    gray.putpixel((10, 10), 255)
    brush = Image.new('L', size, 0)
    brush.putpixel((20, 20), 255)
    brush.putpixel((600, 600), 255)
    value = _data_url_717(brush) if with_brush else None
    selection = {'type': 'mask', 'mask': value, 'preserve_outside': False,
                 'mask_source': {'connected_only': connected_only}}
    connected = _normalize_717(_encode_717(gray), size)

    change, base, sent, saved, soft = local_edit_mask.prepare_mask_edit(source, selection, 'paint here', user_mask=connected)

    active = with_brush and not connected_only
    for xy, expected in [((0, 0), 0), ((10, 10), 255), ((20, 20), 255 if active else 0), ((600, 600), 255 if active else 0)]:
        assert change.getpixel(xy) == expected
    assert [soft.getpixel(xy) for xy in [(0, 0), (10, 10), (20, 20), (600, 600)]] == [
        0, 255, 255 if active else 64, 255 if active else 0]
    with Image.open(io.BytesIO(sent)) as sent_image, Image.open(io.BytesIO(base)) as base_image:
        assert sent_image.format == 'PNG' and sent_image.mode == 'L' and sent_image.tobytes() == change.tobytes()
        assert base_image.tobytes() == source.tobytes()
    assert saved == {'type': 'mask', 'preserve_outside': False}
    assert connected.gray.getpixel((20, 20)) == 64 and selection['mask'] == value


def test_717_prepare_raw_bytes_validates_options_and_persists_only_mask_metadata():
    size = (1024, 1024)
    base = Image.new('RGBA', size)
    raw = _encode_717(Image.new('L', size, 0))
    options = {'asset_id': 'stored-mask', 'channel': 'auto', 'invert': True,
               'fit': 'reject', 'connected_only': True}
    selection = {'type': 'mask', 'mask': 'intentionally invalid ignored brush',
                 'mask_source': {**options, 'untrusted': 'not saved'}}
    change, _, _, saved, soft = local_edit_mask.prepare_mask_edit(base, selection, 'paint here', user_mask=raw)
    assert change.getextrema() == (255, 255) and soft is None
    assert saved == {'type': 'mask', 'preserve_outside': True, 'mask_source': {**options, 'stats': {
        'channel': 'luma', 'source_size': [1024, 1024], 'white_pct': 100.0,
        'soft': False, 'touches_all_sides': True, 'animated': False, 'saturated': False,
    }}}
    selection['mask_source']['connected_only'] = 'false'
    with pytest.raises(ValueError, match='只用连入的蒙版'):
        local_edit_mask.prepare_mask_edit(base, selection, 'paint here', user_mask=raw)


def test_717_brush_only_api_and_hard_connected_path_keep_nearest_and_inward_feathering():
    base = Image.new('RGBA', (1024, 1024), (15, 25, 35, 0))
    brush = _row_717('L', [0, 255])
    legacy = local_edit_mask.prepare_mask_edit(base, {'type': 'mask', 'mask': _data_url_717(brush)}, 'paint here')
    assert len(legacy) == 4 and legacy[0].crop((511, 0, 513, 1)).tobytes() == bytes((0, 255))
    hard = _normalize_717(_encode_717(legacy[0]), base.size)
    changed, _, _, _, soft = local_edit_mask.prepare_mask_edit(base, {'type': 'mask'}, 'paint here', user_mask=hard)
    assert soft is None and changed.tobytes() == legacy[0].tobytes()
    result = composite_model_mask(base, Image.new('RGBA', base.size, (100, 110, 120, 200)), changed, 6, soft_mask=soft)
    assert result.getpixel((511, 0)) == base.getpixel((511, 0))
    assert base.getpixel((512, 0)) != result.getpixel((512, 0)) != result.getpixel((700, 0))


def test_717_sent_mask_drops_too_small_region_at_2048_cap():
    size = (3000, 1500)
    source = Image.new('RGB', size)
    gray = Image.new('L', size)
    gray.putpixel((1, 0), 255)
    connected = _normalize_717(_encode_717(gray), size)
    with pytest.raises(ValueError, match='缩放到发送尺寸后没有白色像素'):
        local_edit_mask.prepare_mask_edit(source, {'type': 'mask'}, 'paint here', user_mask=connected)


def test_717_soft_composite_blends_below_model_threshold_ignores_feather_and_preserves_zero_rgba():
    source = _row_717('RGBA', [(10, 30, 90, 0), (40, 80, 100, 20), (40, 80, 100, 20), (120, 20, 50, 80)])
    model = Image.new('RGBA', source.size, (240, 200, 140, 180))
    mask = _normalize_717(_encode_717(_row_717('L', [0, 64, 128, 255])), source.size)
    result = composite_model_mask(source, model, mask.binary, 50, soft_mask=mask.gray)
    assert result.tobytes() == bytes((10, 30, 90, 0, 90, 110, 110, 60, 140, 140, 120, 100, 240, 200, 140, 180))
