"""Exercise #582's pixel bounds and catalog guard without a provider call."""

import pytest

from app.core import clamp_size_to_spec, parse_size_pair
from tools import validate_model_specs


@pytest.mark.parametrize(('size', 'minimum', 'maximum', 'ratio'), [
    ('240x240', 655_360, 20_000_000, 3),
    ('6400x900', 655_360, 20_000_000, 3),
    ('900x6400', 655_360, 20_000_000, 3),
    ('5000x5000', 921_600, 8_294_400, 16),
])
def test_582_clamped_dimensions_satisfy_declared_geometry(size, minimum, maximum, ratio):
    result = clamp_size_to_spec(size, {
        'min_pixels': minimum, 'max_pixels': maximum, 'max_ratio': ratio, 'size_multiple': 16,
    })
    width, height = parse_size_pair(result)
    original_width, original_height = parse_size_pair(size)
    assert (width < height) == (original_width < original_height)
    assert width % 16 == height % 16 == 0
    assert minimum <= width * height <= maximum
    assert max(width, height) <= ratio * min(width, height)


def test_582_clamp_does_not_confuse_pixel_size_and_tier():
    limits = {'min_pixels': 921_600, 'max_pixels': 8_294_400, 'max_ratio': 16, 'size_multiple': 16}
    assert clamp_size_to_spec('3840x2160', limits) == '3840x2160'
    assert clamp_size_to_spec('auto', limits) == 'auto'


@pytest.mark.parametrize(('limits', 'expected'), [
    ({'size_rule': 'use bounded pixels'}, 'size_rule requires numeric size limits'),
    ({'size_rule': 'use bounded pixels', 'max_pixels': '8000000'}, 'max_pixels: invalid numeric limit'),
    ({'min_pixels': 200, 'max_pixels': 100}, 'min_pixels exceeds max_pixels'),
    ({'max_ratio': 0.5}, 'max_ratio: invalid numeric limit'),
])
def test_582_validator_rejects_text_only_or_impossible_size_rules(limits, expected):
    specs = {'image_models': {'example': {
        'display_name': 'Example', 'supports_vision': False, 'api_type': 'images_generations', 'limits': limits,
    }}}
    assert any(expected in error for error in validate_model_specs.validate_structure(specs))


def test_582_catalog_has_numeric_bounds_for_all_text_rules():
    errors = validate_model_specs.validate_structure(validate_model_specs.load_specs())
    assert not [error for error in errors if 'size_rule' in error or '.limits' in error]
