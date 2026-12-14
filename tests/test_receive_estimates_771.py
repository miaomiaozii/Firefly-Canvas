from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import shutil

import pytest


def test_recent_wire_sizes_are_private_and_partitioned_across_restarts_771(tmp_path):
    from app.services import receive_estimates as sizes

    data = tmp_path / 'data'
    params = {'size': '8192x8192', 'resolution': '8k', 'output_format': 'png', 'prompt': 'never save this'}
    native = sizes.key('native', 'provider', 'model', params)
    assert sizes.lookup_bytes(data, native) is None
    for n in (100, 800):
        sizes.record_success(data, native, n)
    assert sizes.lookup_bytes(data, native) == 450
    for n in (10, 40, 50, 120):
        sizes.record_success(data, native, n)

    other = [
        sizes.key('download', 'provider', 'model', params),
        sizes.key('native', 'different', 'model', params),
        sizes.key('native', 'provider', 'different', params),
        sizes.key('native', 'provider', 'model', {**params, 'size': '8192x4096'}),
        sizes.key('native', 'provider', 'model', {**params, 'output_format': 'webp'}),
    ]
    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(lambda pair: sizes.record_success(data, *pair), zip(other, range(1, 6))))

    reopened = shutil.copytree(data, tmp_path / 'reopened')
    assert sizes.lookup_bytes(reopened, native) == 50
    assert [sizes.lookup_bytes(reopened, k) for k in other] == [1, 2, 3, 4, 5]
    assert sizes.lookup_bytes(reopened, sizes.key('native', 'provider', 'model', {**params, 'prompt': ''})) == 50
    default = {'size': '2048x2048', 'resolution': '2k', 'output_format': ''}
    combined = sizes.key('native', 'provider', 'model', {**default, 'svg_layering': {}})
    assert combined and combined != sizes.key('native', 'provider', 'model', default)
    mixed = {**default, 'image_parameters': {'svg_layering': {}}}
    assert sizes.key('download', 'provider', 'model', mixed) is None
    [file] = reopened.iterdir()
    rows = json.loads(file.read_text(encoding='utf-8'))
    assert rows[native.exact] == [800, 10, 40, 50, 120]
    assert 'never save this' not in file.read_text(encoding='utf-8')


@pytest.mark.parametrize('kind', ['native', 'download'])
def test_pixel_estimates_use_last_five_successes_with_exact_precedence_783(tmp_path, kind):
    from app.services import receive_estimates as sizes

    def spec(**params):
        return sizes.key(kind, 'provider', 'model', {'output_format': 'png', **params})

    for i, rate in enumerate((10, 0.5, 0.25, 0.75, 1, 1.5), 1):
        sample = spec(size=f'{100 * i} * 100', resolution='1k', aspect_ratio=f'{i}:1')
        sizes.record_success(tmp_path, sample, int(rate * 100 * i * 100))
    sizes.record_success(tmp_path, sample, 0)
    target = spec(width=6528, height=4896, resolution='8k', aspect_ratio='4:3')
    assert sizes.lookup_bytes(tmp_path, target) == 6528 * 4896 * 3 // 4
    assert sizes.lookup_bytes(tmp_path, sample) == 90000
    assert sizes.lookup_bytes(tmp_path, spec(size='600x100', resolution='2k', aspect_ratio='6:1')) == 45000
    assert sizes.lookup_bytes(tmp_path, spec(size='auto', resolution='8k', aspect_ratio='4:3')) is None
    assert sizes.lookup_bytes(tmp_path, spec(width=10)) is None
    assert sizes.lookup_bytes(tmp_path, spec(width=10, height=0)) is None
    assert sizes.lookup_bytes(tmp_path, spec(size='400x300', output_format='webp')) is None
    for other in [('download' if kind == 'native' else 'native', 'provider', 'model'),
                  (kind, 'other', 'model'), (kind, 'provider', 'other')]:
        assert sizes.lookup_bytes(tmp_path, sizes.key(*other, {'size': '400x300', 'output_format': 'png'})) is None
    rows = json.loads((tmp_path / 'receive_estimates.json').read_text())
    assert all(len(k) == 64 and int(k, 16) for k in rows)
    assert rows[target.per_pixel] == [0.5, 0.25, 0.75, 1, 1.5]


def test_native_pixel_estimates_round_once_per_batch_and_isolate_svg_783(tmp_path):
    from app.services import receive_estimates as sizes

    def spec(size, **extra):
        return sizes.key('native', 'p', 'm', {'size': size, 'output_format': 'png', **extra})

    sizes.record_success(tmp_path, spec('20x20'), 200)
    mixed = spec('11x11', image_parameters={'svg_layering': {}})
    assert sizes.lookup_bytes(tmp_path, mixed) is None
    sizes.record_success(tmp_path, spec('10x10', svg_layering={}), 400)
    assert sizes.lookup_bytes(tmp_path, mixed) == 484
    assert sizes.lookup_bytes(tmp_path, spec('11x11'), count=2) == 121
    assert sizes.key('download', 'p', 'm', {'width': 11, 'height': 11, 'svg_layering': {}}) is None


def test_legacy_exact_samples_without_pixels_stay_usable_783(tmp_path):
    from app.services import receive_estimates as sizes

    fields = ['native', 'p', 'm', '', '2k', '1:1', 'png']
    legacy = hashlib.sha256(json.dumps(fields).encode()).hexdigest()
    (tmp_path / 'receive_estimates.json').write_text(json.dumps({legacy: [100, 200]}))
    params = {'resolution': '2k', 'aspect_ratio': '1:1', 'output_format': 'png'}
    key = sizes.key('native', 'p', 'm', params)
    assert sizes.lookup_bytes(tmp_path, key) == 150
    sizes.record_success(tmp_path, key, 300)
    assert sizes.lookup_bytes(tmp_path, key) == 200
    assert sizes.lookup_bytes(tmp_path, sizes.key('native', 'p', 'm', {**params, 'size': '2048x2048'})) is None
