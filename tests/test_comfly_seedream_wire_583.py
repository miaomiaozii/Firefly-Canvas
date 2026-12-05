"""#583: exercise Comfly's actual OpenAI-compatible HTTPX request serializer offline."""
import asyncio
import base64
from email import policy
from email.parser import BytesParser
from importlib import import_module
import io
import json
import re
import selectors
import socket
import traceback

import httpx
from PIL import Image
import pytest


_BASE_URL = 'https://comfly-583.invalid/v1'
_MODEL_5 = 'doubao-seedream-5-0'
_MODEL_4 = 'doubao-seedream-4-0-250828'
_NON_SEEDREAM = 'nano-banana-pro'
_PROMPT = 'Draw a synthetic image for #583'
_TOKEN = 'synthetic-comfly-wire-583'
_SIZE = '3840x2160'
_RATIO = '16:9'
_RESOLUTION = '4k'
_MIN_PIXELS = 921_600
_MAX_PIXELS = 4_624_220
_GEOMETRY_KEYS = {'size', 'aspect_ratio', 'aspectRatio', 'resolution', 'image_size', 'imageSize', 'width', 'height'}
_WIRE_CASES = [
    pytest.param('openai', False, id='generations-openai'),
    pytest.param('openai-json', False, id='generations-openai-json'),
    pytest.param('openai', True, id='edits-multipart'),
]


class _InMemorySelector(selectors.SelectSelector):
    def select(self, timeout=None):
        assert not self.get_map() and timeout == 0, 'unexpected I/O or wait in the #583 wire test'
        return []


class _InMemoryLoop(asyncio.SelectorEventLoop):
    def __init__(self):
        super().__init__(selector=_InMemorySelector())

    # Windows asyncio normally creates a TCP loopback socketpair even with MockTransport.
    def _make_self_pipe(self):
        pass

    def _close_self_pipe(self):
        pass


def _comfly_png_583():
    with Image.new('RGB', (29, 23), 'green') as image, io.BytesIO() as data:
        image.save(data, format='PNG')
        return data.getvalue()


@pytest.fixture
def comfly_wire_583(tmp_path, monkeypatch):
    denied = []

    def deny_network(*_args, **_kwargs):
        denied.append(''.join(traceback.format_stack(limit=14)))
        raise AssertionError('no socket or DNS access in the #583 wire test')

    for name in ('socket', 'socketpair', 'create_connection', 'getaddrinfo', 'getnameinfo',
                 'gethostbyname', 'gethostbyname_ex', 'gethostbyaddr'):
        monkeypatch.setattr(socket, name, deny_network)

    with monkeypatch.context() as import_patch:
        # Requests imports urllib3, which otherwise tries to bind ::1 at import time.
        import_patch.setattr(socket, 'has_ipv6', False)
        import app.services as services
        from app import core
        from app.services import _base, generation, image_transport, providers

    png = _comfly_png_583()
    output = base64.b64encode(png).decode('ascii')
    reference_url = '/output/reference-583.png'
    reference_path = tmp_path / 'reference-583.png'
    reference_path.write_bytes(png)

    def provider_key(provider_id):
        assert provider_id == 'comfly'
        return _TOKEN

    def deny_app_runtime():
        pytest.fail('unexpected access to the real app runtime in the #583 wire test')

    async def inline_blocking(fn, /, *args, **kwargs):
        # Real multipart preparation stays on this loop, with no worker wake-up socket.
        return fn(*args, **kwargs)

    runtime = {
        'api_headers': providers.api_headers,
        'provider_env_key_value': provider_key,
        'output_file_from_url': {reference_url: reference_path}.__getitem__,
    }
    monkeypatch.setattr(core, '_app_main', deny_app_runtime)
    monkeypatch.setattr(_base, '_main', runtime.__getitem__)
    monkeypatch.setattr(services, '_main', runtime.__getitem__)
    monkeypatch.setattr(generation, '_diag_emit', lambda *_args, **_kwargs: None)
    monkeypatch.setattr(generation, 'load_upstream_direct', lambda: False)
    monkeypatch.setattr(import_module('app.services.multipart_edit_budget'),
                        'run_blocking_to_completion', inline_blocking)

    def generate(model, mode, edits):
        # The product recognizes Comfly by ID or base URL; no production settings are loaded.
        provider = {
            'id': 'comfly', 'name': 'Synthetic #583', 'protocol': 'openai',
            'base_url': _BASE_URL, 'image_request_mode': mode, 'image_models': [model],
        }
        requests = []

        def receive(request):
            requests.append(request)
            endpoint = 'edits' if edits else 'generations'
            assert request.method == 'POST'
            assert request.url == httpx.URL(f'{_BASE_URL}/images/{endpoint}')
            assert request.headers['authorization'] == f'Bearer {_TOKEN}'
            assert int(request.headers['content-length']) == len(request.content)
            return httpx.Response(200, json={'data': [{'b64_json': output}]})

        def offline_client(provider=None, **options):
            return image_transport.create_image_transport_client(
                provider, transport=httpx.MockTransport(receive), trust_env=False, **options)

        with monkeypatch.context() as request_patch, asyncio.Runner(loop_factory=_InMemoryLoop) as runner:
            request_patch.setattr(generation, '_create_image_transport_client', offline_client)
            image, _raw = runner.run(generation.generate_ai_image(
                _PROMPT, _SIZE, 'high', model, [{'url': reference_url}] if edits else [],
                provider_id=provider['id'], approved_provider=provider, preserve_model=True, lock_model=True,
                image_parameters={'aspect_ratio': _RATIO, 'resolution': _RESOLUTION},
            ))
        assert image['value'] == output
        request, = requests
        return request

    yield generate
    assert not denied, '\n'.join(denied)


def _wire_fields(request, model, edits):
    content_type = request.headers['content-type']
    if edits:
        message = BytesParser(policy=policy.default).parsebytes(
            b'Content-Type: ' + content_type.encode('ascii') + b'\r\n\r\n' + request.content)
        assert message.is_multipart() and message.get_content_type() == 'multipart/form-data'
        fields, files = {}, []
        for part in message.iter_parts():
            assert part.get_content_disposition() == 'form-data'
            name = part.get_param('name', header='Content-Disposition')
            content = part.get_payload(decode=True)
            if part.get_filename() is not None:
                files.append(name)
                assert part.get_filename() in {'reference-583.png', 'reference-583.webp'}
                assert part.get_content_type() in {'image/png', 'image/webp'}
                with Image.open(io.BytesIO(content)) as image, Image.open(io.BytesIO(_comfly_png_583())) as reference:
                    assert image.size == reference.size and image.convert('RGB').tobytes() == reference.tobytes()
            else:
                assert name not in fields, name
                fields[name] = content.decode('utf-8')
        assert files == ['image']
    else:
        assert content_type == 'application/json'
        fields = json.loads(request.content)
    assert fields['model'] == model and fields['prompt'] == _PROMPT
    return fields


def _comfly_geometry_583(value):
    if isinstance(value, dict):
        for key, field in value.items():
            for token in set(re.split(r'[.\[\]]+', key)) & _GEOMETRY_KEYS:
                yield token, field
            yield from _comfly_geometry_583(field)
    elif isinstance(value, list):
        for field in value:
            yield from _comfly_geometry_583(field)


@pytest.mark.parametrize(('mode', 'edits'), _WIRE_CASES)
def test_comfly_seedream_5_583_serializes_bounded_wide_size(comfly_wire_583, mode, edits):
    request = comfly_wire_583(_MODEL_5, mode, edits)
    body = _wire_fields(request, _MODEL_5, edits)
    size = body.get('size')
    assert isinstance(size, str) and re.fullmatch(r'[1-9]\d*x[1-9]\d*', size), (
        f'Seedream 5.0 requires an explicit pixel size; actual wire fields: {body}')
    width, height = map(int, size.split('x'))
    assert _MIN_PIXELS <= width * height <= _MAX_PIXELS, body
    assert width % 16 == height % 16 == 0, body
    assert abs(width * 9 / (height * 16) - 1) < 0.01, body
    assert list(_comfly_geometry_583(body)) == [('size', size)], body


@pytest.mark.parametrize(('mode', 'edits'), _WIRE_CASES)
@pytest.mark.parametrize('model', [_MODEL_4, _NON_SEEDREAM])
def test_comfly_583_older_and_non_seedream_keep_compat_geometry(comfly_wire_583, mode, edits, model):
    request = comfly_wire_583(model, mode, edits)
    body = _wire_fields(request, model, edits)
    expected = {'aspect_ratio': _RATIO}
    if model == _NON_SEEDREAM:
        expected['image_size'] = '4K'
    assert dict(_comfly_geometry_583(body)) == expected


def test_comfly_583_publishes_bounds_instead_of_stale_comfly_sizes_and_preflights():
    from app.core import normalize_provider, route_image_generation
    from firefly_generation import ImageGenerationRequest, ModelRoutingError

    model = 'DOUBAO-SEEDREAM-5-0-PRO-260128'
    stale = ['4096x4096', '3840x2160', '3840x1648']
    old_table = {'resolutions': ['1k', '2k', '4k'], 'sizes': stale, 'aspect_ratios': ['1:1', '16:9']}
    raw = {'id': 'provider-583', 'base_url': _BASE_URL, 'protocol': 'openai',
           'image_models': [model, _MODEL_4], 'image_model_capabilities': {model: old_table, _MODEL_4: old_table}}
    provider = normalize_provider(raw)
    affected, old = (provider['image_model_capabilities'][m] for m in (model, _MODEL_4))
    assert (affected['spec_model'], affected['min_pixels'], affected['max_pixels'], affected['max_ratio'],
            affected['size_alignment']) == ('seedream-v5.0', _MIN_PIXELS, _MAX_PIXELS, 16, 16)
    assert affected['resolutions'] == ['1k', '2k'] and 'sizes' not in affected
    assert (old['sizes'], old['resolutions']) == (stale, ['1k', '2k', '4k'])
    assert normalize_provider(provider)['image_model_capabilities'] == provider['image_model_capabilities']

    allowed = ImageGenerationRequest('synthetic', '2048x1152', 2048, 1152, '16:9', '2k')
    assert route_image_generation(allowed, [provider], provider_id=provider['id'], model=model).model == model
    invalid = ImageGenerationRequest('synthetic', _SIZE, 3840, 2160, '16:9', '4k')
    with pytest.raises(ModelRoutingError) as rejected:
        route_image_generation(invalid, [provider], provider_id=provider['id'], model=model)
    assert set(rejected.value.incompatible_parameters) == {'size', 'resolution'}
    assert route_image_generation(invalid, [provider], provider_id=provider['id'], model=_MODEL_4).model == _MODEL_4

    unrelated_mode = normalize_provider({**raw, 'image_request_mode': 'openai-responses'})
    assert unrelated_mode['image_model_capabilities'][model]['sizes'] == stale
