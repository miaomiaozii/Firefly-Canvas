from concurrent.futures import ThreadPoolExecutor
import json
import shutil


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
    assert rows[native] == [800, 10, 40, 50, 120]
    assert 'never save this' not in file.read_text(encoding='utf-8')
