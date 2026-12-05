"""#583: enforce Seedream's native Ark size bounds, including the final POST."""
import asyncio
from importlib import import_module
import json
from pathlib import Path
import re
import selectors
import socket

import httpx
import pytest


_BANDS = {
    '4.0': (921_600, 16_777_216, 16),
    '4.5': (3_686_400, 16_777_216, 16),
    '5.0': (921_600, 4_624_220, 16),
    '5.5': (921_600, 8_294_400, 16),
}
_MODELS = {
    '4.0': 'doubao-seedream-4-0-250828',
    '4.5': 'doubao-seedream-4-5-251128',
    '5.0': 'doubao-seedream-5-0-pro-260128',
    '5.5': 'doubao-seedream-5-5-260501',
}
_SELECTORS = ('1k', '2k', '4k')
_PROMPT = 'Synthetic Ark geometry test for #583'
_TOKEN = 'synthetic-ark-583'
_HOST = 'https://ark.invalid'
_OUTPUT = 'https://result.invalid/synthetic.png'


def _canvas_presets():
    from app.constants import BASE_DIR

    # The canvas sends explicit WxH, not the selector token. Read both tables so
    # a newly added ratio automatically enters the matrix with its actual input.
    source = (Path(BASE_DIR) / 'static/js/smart-canvas.js').read_text(encoding='utf-8')
    size_map = re.search(r'^const SIZE_MAP = \{(.*?)^\};', source, re.M | re.S).group(1)
    presets = re.search(r'^const IMAGE_RATIO_PRESETS = \[(.*?)^\];', source, re.M | re.S).group(1)
    rows = {
        key: dict(re.findall(r"'([^']+)'\s*:\s*'(\d+x\d+)'", entries))
        for key, entries in re.findall(r'(\w+)\s*:\s*\{([^}]+)\}', size_map)
    }
    ratios = dict(re.findall(r"\[\s*'([^']+)'\s*,\s*'(\d+:\d+)'", presets))
    assert rows and rows.keys() == ratios.keys()
    return [pytest.param(row[selector], id=f'{selector}-{ratios[key]}')
            for selector in _SELECTORS for key, row in rows.items()]


def _assert_ark_size(version, size, *, source):
    match = re.fullmatch(r'([1-9]\d*)x([1-9]\d*)', size) if isinstance(size, str) else None
    assert match, f'Seedream {version}, {source}: expected explicit WxH, got {size!r}'
    width, height = map(int, match.groups())
    minimum, maximum, ratio = _BANDS[version]
    pixels = width * height
    context = f'Seedream {version}, {source} -> {size} ({pixels} pixels)'
    assert minimum <= pixels <= maximum, f'{context}; expected [{minimum}, {maximum}]'
    assert max(width, height) <= ratio * min(width, height), f'{context}; exceeds {ratio}:1'
    return pixels


@pytest.mark.parametrize('version', _BANDS)
def test_registered_seedream_pixel_band(version):
    from app.services.model_specs import get_model_spec

    limits = get_model_spec(f'seedream-v{version}')['limits']
    assert (limits['min_pixels'], limits['max_pixels'], limits['max_ratio']) == _BANDS[version]


@pytest.mark.parametrize('version', ('5.0', '5.5'))
@pytest.mark.parametrize('size', _canvas_presets())
def test_ark_normalizer_keeps_canvas_selector_in_official_band(version, size):
    from app.core import normalize_volcengine_size

    normalized = normalize_volcengine_size(size, _MODELS[version])
    pixels = _assert_ark_size(version, normalized, source=size)
    width, height = map(int, size.split('x'))
    requested = width * height
    # A valid larger preset must not silently collapse to the old 2K area.
    if 2048 ** 2 < requested <= _BANDS[version][1]:
        assert pixels >= requested * 0.98, f'Seedream {version}: {size} ({requested}px) shrank to {normalized}'


@pytest.mark.parametrize('version', ('4.0', '4.5'))
def test_ark_4x_four_k_token_keeps_full_square(version):
    from app.core import normalize_volcengine_size

    assert normalize_volcengine_size('4k', _MODELS[version]) == '4096x4096'


@pytest.mark.parametrize('version', ('5.0', '5.5'))
def test_ark_5x_four_k_token_obeys_family_ceiling(version):
    from app.core import normalize_volcengine_size

    _assert_ark_size(version, normalize_volcengine_size('4k', _MODELS[version]), source='4k')


@pytest.mark.parametrize('version,size', [
    ('4.0', '1024x1024'),
    ('4.0', '4096x4096'),
    ('4.5', '3584x3200'),
    ('5.0', '2304x1984'),
    ('5.5', '3200x2400'),
    ('5.5', '2880x2880'),
])
def test_ark_normalizer_keeps_in_band_explicit_geometry(version, size):
    from app.core import normalize_volcengine_size

    _assert_ark_size(version, size, source='test input')
    assert normalize_volcengine_size(size, f'seedream-v{version}') == size


@pytest.mark.parametrize('version', ('5.0', '5.5'))
def test_ark_normalizer_caps_explicit_ratio_outlier(version):
    from app.core import normalize_volcengine_size

    size = '9600x480'
    _assert_ark_size(version, normalize_volcengine_size(size, _MODELS[version]), source=size)


def test_ark_45_raises_same_low_preset_that_40_accepts():
    from app.core import normalize_volcengine_size

    size = '1024x1024'
    _assert_ark_size('4.5', normalize_volcengine_size(size, _MODELS['4.5']), source=size)


class _InMemorySelector(selectors.SelectSelector):
    def select(self, timeout=None):
        assert not self.get_map() and timeout == 0, 'unexpected I/O or wait in native Ark wire test'
        return []


class _InMemoryLoop(asyncio.SelectorEventLoop):
    def __init__(self):
        super().__init__(selector=_InMemorySelector())

    # Even MockTransport normally causes Windows asyncio to open a socketpair.
    def _make_self_pipe(self):
        pass

    def _close_self_pipe(self):
        pass


@pytest.fixture(autouse=True)
def no_socket_io(monkeypatch):
    def deny_socket(*_args, **_kwargs):
        pytest.fail('native Ark test attempted real socket I/O')

    monkeypatch.setattr(socket, 'socket', deny_socket)
    monkeypatch.setattr(socket, 'socketpair', deny_socket)
    monkeypatch.setattr(socket, 'getaddrinfo', deny_socket)
    # urllib3 runs a loopback IPv6 bind probe on its first import.
    with monkeypatch.context() as bootstrap:
        bootstrap.setattr(socket, 'has_ipv6', False)
        import_module('urllib3.util.connection')


@pytest.fixture
def ark_request(monkeypatch):
    import app.services as services
    from app.services import generation, image_transport, providers

    def send(model, size, *, preserve_size, refs=(), image_parameters=None):
        requests = []
        response = {'data': [{'url': _OUTPUT}]}

        def receive(request):
            requests.append(request)
            return httpx.Response(200, json=response)

        def offline_client(provider=None, **options):
            return image_transport.create_image_transport_client(
                provider, transport=httpx.MockTransport(receive), trust_env=False, **options,
            )

        # Only bind runtime dependencies: no application startup, provider store,
        # disk references or real credentials. The native adapter still builds the request.
        runtime = {
            'api_headers': providers.api_headers,
            'provider_env_key_value': lambda _provider_id: _TOKEN,
            'reference_to_data_url': lambda ref, **_kwargs: ref,
        }
        monkeypatch.setattr(services, '_main', runtime.__getitem__)
        monkeypatch.setattr(generation, 'load_upstream_direct', lambda: False)
        monkeypatch.setattr(generation, '_create_image_transport_client', offline_client)
        provider = {'id': 'offline-ark-583', 'protocol': 'volcengine', 'base_url': _HOST}
        with asyncio.Runner(loop_factory=_InMemoryLoop) as runner:
            image, raw = runner.run(generation.generate_volcengine_provider_image(
                _PROMPT, size, model, list(refs), provider=provider, preserve_size=preserve_size,
                image_parameters=image_parameters,
            ))

        assert image['value'] == _OUTPUT and raw == response
        request, = requests
        assert request.method == 'POST'
        assert str(request.url) == _HOST + '/api/v3/images/generations'
        assert request.headers['authorization'] == f'Bearer {_TOKEN}'
        assert request.headers['content-type'] == 'application/json'
        return request

    return send


@pytest.mark.parametrize('version', ('5.0', '5.5'))
@pytest.mark.parametrize('size', ('4k', '4096x4096', '256x256', 'auto'), ids=('selector', 'clamp-max', 'raise-min', 'default'))
@pytest.mark.parametrize('preserve_size', (False, True), ids=('normalize', 'preserve'))
def test_native_ark_applies_known_family_bounds_even_with_preserve_size(ark_request, version, size, preserve_size):
    from app.core import normalize_volcengine_size

    model = _MODELS[version]
    body = json.loads(ark_request(model, size, preserve_size=preserve_size).content)
    actual = body.get('size')
    _assert_ark_size(version, actual, source=f'POST {size!r}, preserve_size={preserve_size}')
    assert body == {'model': model, 'prompt': _PROMPT, 'size': normalize_volcengine_size(size, model),
                    'response_format': 'url'}


def test_native_ark_preserve_valid_40_size_and_ordered_references(ark_request):
    model = _MODELS['4.0']
    size = '2048x1152'
    refs = ('https://ref.invalid/a.png', 'https://ref.invalid/b.png', 'https://ref.invalid/a.png')
    body = json.loads(ark_request(model, size, preserve_size=True, refs=refs).content)
    assert body == {'model': model, 'prompt': _PROMPT, 'size': size, 'response_format': 'url', 'image': list(refs)}


def test_native_ark_approval_uses_wire_size_without_reinterpreting_explicit_geometry(ark_request):
    from app.services.agent_image_specs import agent_image_wire_fields

    model = _MODELS['5.5']
    provider = {'id': 'offline-ark-583', 'protocol': 'volcengine', 'base_url': _HOST}
    stale_hint = {'aspect_ratio': '1:1', 'resolution': '2k'}
    explicit = '1857x1239'
    native = json.loads(ark_request(model, explicit, preserve_size=True, image_parameters=stale_hint).content)
    assert native['size'] == explicit
    assert agent_image_wire_fields(provider, model, explicit, '', stale_hint) == {'size': explicit}
    large = json.loads(ark_request(model, '4096x4096', preserve_size=True, image_parameters=stale_hint).content)
    assert large['size'] == '2880x2880'
    assert agent_image_wire_fields(provider, model, '4096x4096', '', stale_hint) == {'size': '2880x2880'}


@pytest.mark.parametrize('model,size,preserve_size,expected', [
    ('ep-offline-legacy', ' 00384X0192 ', True, ' 00384X0192 '),
    ('seedream-offline-legacy', ' 00384X0192 ', True, ' 00384X0192 '),
    ('seedream-offline-legacy', '4k', False, '4096x4096'),
])
def test_native_ark_unknown_model_keeps_legacy_request_bytes(ark_request, model, size, preserve_size, expected):
    request = ark_request(model, size, preserve_size=preserve_size)
    legacy_body = {'model': model, 'prompt': _PROMPT, 'size': expected, 'response_format': 'url'}
    assert request.content == json.dumps(legacy_body, separators=(',', ':')).encode('utf-8')


@pytest.mark.parametrize('version', ('5.0', '5.5'))
def test_ark_friendly_error_explains_upper_pixel_bound(version):
    from app.core import friendly_image_error_detail

    limit = _BANDS[version][1]
    size = '4096x4096'
    detail = friendly_image_error_detail(f'image size must be at most {limit} pixels', size, _MODELS[version])
    assert size in detail
    assert str(limit) in detail.replace(',', '')
    assert any(hint in detail for hint in ('调低', '降低', '缩小', '更小', '减小', '下调'))
