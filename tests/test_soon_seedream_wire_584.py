"""#584: intercept actual Soon generation JSON and multipart requests in HTTPX."""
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

from fastapi import HTTPException
import httpx
from PIL import Image
import pytest


_SOON = 'https://api.soonstudio.ai/v1'
_MODEL = 'seedream-v5.5'
_PROMPT = 'Draw a synthetic image for #584'
_TOKEN = 'synthetic-wire-584'
_MIN_PIXELS = 921_600
_MAX_PIXELS = 8_294_400
_OTHER_GEOMETRY = {'resolution', 'aspect_ratio', 'aspectRatio', 'image_size', 'imageSize', 'width', 'height'}


class _InMemorySelector(selectors.SelectSelector):
    def select(self, timeout=None):
        assert not self.get_map() and timeout == 0, 'unexpected I/O or wait in the in-memory wire test'
        return []


class _InMemoryLoop(asyncio.SelectorEventLoop):
    def __init__(self):
        super().__init__(selector=_InMemorySelector())

    # Windows asyncio normally creates a loopback socketpair, even with MockTransport.
    def _make_self_pipe(self):
        pass

    def _close_self_pipe(self):
        pass


def _png(color):
    with Image.new('RGB', (29, 23), color) as image, io.BytesIO() as data:
        image.save(data, format='PNG')
        return data.getvalue()


@pytest.fixture
def seedream_wire_584(tmp_path, monkeypatch):
    def deny_socket(*_args, **_kwargs):
        raise PermissionError('no sockets in the #584 wire test')

    monkeypatch.setattr(socket, 'socket', deny_socket)
    monkeypatch.setattr(socket, 'getaddrinfo', deny_socket)
    import app.services as services
    from app.services import generation, image_transport, providers

    requests = []
    output = base64.b64encode(_png('green')).decode('ascii')
    ref_files = {}

    def add_refs(count):
        refs = []
        for index in range(count):
            path = tmp_path / f'reference-{index}.png'
            path.write_bytes(_png((index * 17, 25, 255 - index * 17)))
            url = f'/output/{path.name}'
            ref_files[url] = path
            refs.append({'url': url})
        return refs

    def receive(request):
        requests.append(request)
        assert request.method == 'POST' and len(requests) == 1
        assert int(request.headers['content-length']) == len(request.content)
        assert request.headers['authorization'] == f'Bearer {_TOKEN}'
        return httpx.Response(200, json={'data': [{'b64_json': output}]})

    def offline_client(provider=None, **options):
        return image_transport.create_image_transport_client(
            provider, transport=httpx.MockTransport(receive), trust_env=False, **options)

    async def inline_blocking(fn, /, *args, **kwargs):
        # Keep real file preparation on this socketless loop; a worker would require a wake-up pipe.
        return fn(*args, **kwargs)

    # Bind only runtime dependencies, so the application and its settings/store never start.
    runtime = {
        'api_headers': providers.api_headers,
        'provider_env_key_value': lambda _provider_id: _TOKEN,
        'output_file_from_url': ref_files.__getitem__,
        'local_media_adapter_path': lambda url, kind: ref_files[url],
    }
    monkeypatch.setattr(services, '_main', runtime.__getitem__)
    monkeypatch.setattr(generation, '_diag_emit', lambda *_args, **_kwargs: None)
    monkeypatch.setattr(generation, 'load_upstream_direct', lambda: False)
    monkeypatch.setattr(generation, '_create_image_transport_client', offline_client)
    monkeypatch.setattr(import_module('app.services.multipart_edit_budget'),
                        'run_blocking_to_completion', inline_blocking)

    def generate(size, ratio, resolution, *, refs=(), base_url=_SOON, mode='openai', model=_MODEL):
        provider = {
            'id': 'offline-584', 'name': 'Offline #584', 'protocol': 'openai',
            'base_url': base_url, 'image_request_mode': mode, 'image_models': [model],
        }
        with asyncio.Runner(loop_factory=_InMemoryLoop) as runner:
            image, _raw = runner.run(generation.generate_ai_image(
                _PROMPT, size, 'high', model, list(refs), provider_id=provider['id'],
                preserve_model=True, lock_model=True, approved_provider=provider,
                image_parameters={'aspect_ratio': ratio, 'resolution': resolution},
            ))
        assert image['value'] == output
        request, = requests
        return request

    return generate, add_refs, ref_files, requests


def _multipart(request):
    header = request.headers['content-type']
    message = BytesParser(policy=policy.default).parsebytes(
        b'Content-Type: ' + header.encode('ascii') + b'\r\n\r\n' + request.content)
    assert message.is_multipart() and message.get_content_type() == 'multipart/form-data', header
    fields, files = {}, []
    for part in message.iter_parts():
        assert part.get_content_disposition() == 'form-data'
        name = part.get_param('name', header='Content-Disposition')
        content = part.get_payload(decode=True)
        if part.get_filename() is not None:
            files.append((name, part.get_filename(), part.get_content_type(), content))
        else:
            assert name not in fields, name
            fields[name] = content.decode('utf-8')
    return fields, files


def _geometry_paths(value, path=()):
    if isinstance(value, dict):
        for key, item in value.items():
            child = (*path, key)
            if set(re.split(r'[.\[\]]+', key)) & (_OTHER_GEOMETRY | {'size'}):
                yield child
            yield from _geometry_paths(item, child)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _geometry_paths(item, (*path, index))
    elif isinstance(value, str) and value.lstrip().startswith(('{', '[')):
        try:
            decoded = json.loads(value)
        except json.JSONDecodeError:
            return
        yield from _geometry_paths(decoded, path)


def _assert_geometry(body, ratio, resolution):
    assert list(_geometry_paths(body)) == [('size',)], body
    assert isinstance(body['size'], str) and re.fullmatch(r'\d+x\d+', body['size']), body
    width, height = map(int, body['size'].split('x'))
    assert width % 16 == height % 16 == 0, body
    assert _MIN_PIXELS <= width * height <= _MAX_PIXELS, body
    x, y = map(int, ratio.split(':'))
    assert abs(width * y / (height * x) - 1) < 0.01, body
    if resolution == '4k':
        # A larger square would exceed the cap; a smaller one would silently underfill this 4K request.
        assert width == height == 2880, body


@pytest.mark.parametrize('edits', [False, True], ids=['generations-json', 'edits-multipart'])
@pytest.mark.parametrize(('input_size', 'ratio', 'resolution', 'mode'), [
    pytest.param('4096x4096', '1:1', '4k', 'openai', id='square-4k-cap'),
    pytest.param('1365x2048', '2:3', '2k', 'openai-json', id='portrait-2k-explicit-json'),
    pytest.param('1024x439', '21:9', '1k', 'openai', id='ultrawide-1k-floor'),
])
def test_soon_seedream_584_serializes_only_aligned_size(seedream_wire_584, edits, input_size, ratio, resolution, mode):
    generate, add_refs, ref_files, _ = seedream_wire_584
    refs = add_refs(2) if edits else []
    expected_files = [('image', path.name, 'image/png', path.read_bytes()) for path in ref_files.values()]
    request = generate(input_size, ratio, resolution, refs=refs, mode=mode)
    if edits:
        assert request.url == httpx.URL(f'{_SOON}/images/edits?async=true')
        assert request.headers['x-studio-channel-group'] == 'default'
        assert request.headers['x-studio-request-model'] == _MODEL
        body, attachments = _multipart(request)
        assert attachments == expected_files
    else:
        assert request.url.copy_with(query=None) == httpx.URL(f'{_SOON}/images/generations')
        assert request.headers['content-type'] == 'application/json'
        body = json.loads(request.content)
    assert body['model'] == _MODEL and body['prompt'] == _PROMPT
    _assert_geometry(body, ratio, resolution)
    if mode == 'openai':
        assert body['quality'] == 'high'
    else:
        assert 'quality' not in body


@pytest.mark.parametrize('mode', ['openai', 'openai-json'])
def test_soon_seedream_584_rejects_eleven_refs_before_sending(seedream_wire_584, mode):
    generate, add_refs, _, requests = seedream_wire_584
    with pytest.raises(HTTPException) as rejected:
        generate('1365x2048', '2:3', '2k', refs=add_refs(11), mode=mode)
    assert rejected.value.status_code == 400
    assert not requests


def test_non_soon_seedream_584_keeps_compat_geometry(seedream_wire_584):
    generate, _, _, _ = seedream_wire_584
    base = 'https://api.soonstudio.ai.example.invalid/v1'
    request = generate('1365x2048', '2:3', '2k', base_url=base)
    assert request.url == httpx.URL(f'{base}/images/generations')
    body = json.loads(request.content)
    assert {key: body.get(key) for key in ('aspect_ratio', 'resolution', 'size')} == {
        'aspect_ratio': '2:3', 'resolution': '2k', 'size': None,
    }


@pytest.mark.parametrize(('model', 'size', 'ratio', 'minimum', 'maximum'), [
    ('ByteDance/DOUBAO-SEEDREAM-5-0-PRO-260128', '4096x4096', '1:1', 921600, 4624220),
    ('SEEDREAM-V5-FLASH', '512x8192', '1:16', 921600, 4624220),
    ('doubao-seedream-4-0-250828', '7000x7000', '1:1', 921600, 16777216),
    ('Doubao-Seedream-4-5-251128', '1024x439', '21:9', 3686400, 16777216),
    ('DOUBAO-SEEDREAM-5-5-260501', '4096x4096', '1:1', 921600, 8294400),
])
def test_soon_seedream_584_family_wire_bounds(seedream_wire_584, model, size, ratio, minimum, maximum):
    generate, _, _, _ = seedream_wire_584
    request = generate(size, ratio, '', model=model)
    body = json.loads(request.content)
    assert body['model'] == model
    assert list(_geometry_paths(body)) == [('size',)]
    width, height = map(int, body['size'].split('x'))
    assert width % 16 == height % 16 == 0
    assert minimum <= width * height <= maximum
    x, y = map(int, ratio.split(':'))
    assert abs(width * y / (height * x) - 1) < 0.01


@pytest.mark.parametrize(('model', 'canonical', 'minimum', 'maximum', 'tiers', 'references'), [
    ('SEEDREAM-V5-FLASH', 'seedream-v5.0', 921600, 4624220, ['1k', '1.5k', '2k'], 10),
    ('doubao-seedream-4-0-250828', 'seedream-v4.0', 921600, 16777216, ['1k', '2k', '4k'], 14),
    ('Doubao-Seedream-4-5-251128', 'seedream-v4.5', 3686400, 16777216, ['2k', '4k'], 14),
    ('DOUBAO-SEEDREAM-5-5-260501', 'seedream-v5.5', 921600, 8294400, ['1k', '1.5k', '2k'], 10),
])
def test_soon_seedream_584_registry_and_preflight(model, canonical, minimum, maximum, tiers, references):
    from app.core import normalize_image_model_capabilities, normalize_provider, route_image_generation
    from firefly_generation import ImageGenerationRequest, ModelRoutingError

    provider = {'id': 'soon-584-fixture', 'base_url': _SOON, 'image_models': [model]}
    caps = normalize_image_model_capabilities({}, [model], provider)[model]
    assert (caps['spec_model'], caps['size_alignment'], caps['min_pixels'], caps['max_pixels'],
            caps['resolutions'], caps['max_ratio'], caps['max_reference_images']) == (
                canonical, 16, minimum, maximum, tiers, 16, references)
    native = {**provider, 'id': 'volcengine', 'base_url': 'https://ark.example.invalid', 'protocol': 'volcengine'}
    other = {**provider, 'id': 'other-584-fixture', 'base_url': 'https://openai.example.invalid'}
    native_caps = normalize_image_model_capabilities({}, [model], native)[model]
    assert (native_caps['spec_model'], native_caps['min_pixels'], native_caps['max_pixels'],
            native_caps['resolutions'], native_caps['max_ratio'], native_caps['max_reference_images']) == (
                canonical, minimum, maximum, tiers, 16, references)
    assert 'size_alignment' not in native_caps
    for out_of_scope in (other, {**provider, 'image_request_mode': 'openai-responses'}):
        outside = normalize_image_model_capabilities({}, [model], out_of_scope)[model]
        assert 'size_alignment' not in outside and 'spec_model' not in outside
    for overrides in ({'protocol': 'gemini'}, {'image_request_mode': 'openai-responses'},
                      {'model_protocols': {model: 'gemini'}},
                      {'model_request_modes': {model: 'openai-responses'}}):
        saved = normalize_provider({**provider, **overrides})
        assert 'size_alignment' not in saved['image_model_capabilities'][model]
    saved_soon = normalize_provider({**provider, 'image_request_mode': 'openai-json'})
    assert saved_soon['image_model_capabilities'][model]['size_alignment'] == 16
    geometry = dict(prompt='Offline #584', size='2048x2048', width=2048, height=2048,
                    aspect_ratio='1:1', resolution='2k')
    allowed = ImageGenerationRequest(**geometry, reference_asset_ids=tuple(f'asset-{n}' for n in range(references)))
    assert route_image_generation(allowed, [provider], provider_id=provider['id'], model=model)
    too_many = ImageGenerationRequest(**geometry, reference_asset_ids=(*allowed.reference_asset_ids, 'extra'))
    with pytest.raises(ModelRoutingError) as rejected:
        route_image_generation(too_many, [provider], provider_id=provider['id'], model=model)
    assert 'reference_count' in str(rejected.value)
