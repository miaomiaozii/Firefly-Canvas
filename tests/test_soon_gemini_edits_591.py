"""#591: real Browser and approved Agent requests through Soon's offline provider."""
import base64
from email.message import Message
import hashlib
import io
import json
from pathlib import Path
import re

import httpx
import pytest
from PIL import Image

import main
from firefly_projects import ProjectStore
from tests.test_multipart_reference_budget_589 import synthetic_png_589
from tests.test_soon_async_edits_590 import (
    _ASSET_IP, _ASSET_PATH, _KEY, _POLL_PATH, _PROMPT, _PROVIDER, _SOON, _UPSTREAM_TASK,
    _multipart_590, _png_590, soon_edits_590,  # noqa: F401
)


_PREVIEW_591 = 'gemini-3.1-flash-image-preview'
_LITE_591 = 'gemini-3.1-flash-lite-image'
_NATIVE_591 = 'gemini-3-pro-image'
_OTHER_591 = 'https://api.soonstudio.ai.example.invalid/v1'
_EDIT_591 = httpx.URL(f'{_SOON}/images/edits?async=true')
_POLL_591 = httpx.URL(f'https://api.soonstudio.ai{_POLL_PATH}')
_ASSET_591 = httpx.URL(f'https://{_ASSET_IP}{_ASSET_PATH}')
_SIZES_591 = {'1k': '1536x1024', '2k': '2048x1360', '4k': '3520x2352'}


@pytest.fixture(scope='module')
def long_reference_591():
    payload = synthetic_png_589(4096, noise_rows=1700)
    assert 27_500_000 < len(payload) < 28_500_000
    return payload


def _setup_591(h, model, resolution, references, **provider_overrides):
    h.provider.update(
        image_models=[model],
        image_model_capabilities={
            model: {'arbitrary_size': True, 'resolutions': ['1k', '2k', '4k'], 'aspect_ratios': ['3:2']},
        },
        **provider_overrides,
    )
    originals = [
        h.store.import_media(h.pid, content, f'reference-591-{index}.png', 'image/png')
        for index, content in enumerate(references)
    ]
    mutations = [{'op': 'remove_edge', 'edge_id': 'ref-590'}]
    node = h.store.find_canvas_node(h.pid, 'result')
    node['runSettings'] = {
        **node['runSettings'], 'model': model, 'aspect_ratio': '3:2', 'resolution': resolution, 'quality': 'high',
    }
    node['runSettings'].pop('ratio')
    mutations.append({'op': 'upsert_node', 'node': node})
    for index, original in enumerate(originals):
        source, asset = f'source-591-{index}', original['asset_id']
        mutations.extend([
            {'op': 'upsert_node', 'node': {'id': source, 'type': 'smart-image', 'images': [{'asset_id': asset}]}},
            {'op': 'upsert_edge', 'edge': {
                'id': f'ref-591-{index}', 'kind': 'input', 'agentRef': True, 'from': source, 'to': 'result',
                'order': index + 1, 'role': 'general', 'enabled': True, 'asset_id': asset,
            }},
        ])
    h.revision = h.store.apply_mutations(h.pid, mutations, base_revision=h.revision)['revision']

    def submit_browser():
        response = h.client.post(f'/api/project-library/{h.pid}/image-generation-tasks', json={
            'prompt': _PROMPT, 'routing_mode': 'manual', 'provider_id': _PROVIDER, 'model': model,
            'size': _SIZES_591[resolution], 'quality': 'high', 'aspect_ratio': '3:2', 'resolution': resolution,
            'reference_asset_ids': [asset['asset_id'] for asset in originals],
            'result_node_id': 'result', 'base_revision': h.revision, 'n': 1,
        })
        assert response.status_code == 202, response.text
        h.task_id = response.json()['task_id']

    h.submit_browser = submit_browser
    receive = h.receive

    def receive_591(request):
        if request.method == 'POST' and request.url != _EDIT_591:
            # Keep legacy calls observable on RED, without asking generateContent to interpret an edits receipt.
            h.posts.append(request)
            h.calls.append(('POST', request.url))
            return httpx.Response(200, json={'data': [{'b64_json': base64.b64encode(h.output).decode('ascii')}]})
        return receive(request)

    h.receive = receive_591
    return originals


def _prompt_591(entry, count):
    if entry == 'agent' and count:
        return f'参考图说明：{"；".join(f"图{n}：普通" for n in range(1, count + 1))}。\n\n{_PROMPT}'
    return _PROMPT


def _assert_soon_post_591(h, model, resolution, inputs, originals, entry):
    post, = h.posts
    assert post.url == _EDIT_591, f'{model} must use Soon async edits when it has references'
    assert post.headers['authorization'] == f'Bearer {_KEY}'
    assert post.headers['accept'] == 'application/json'
    assert 'x-goog-api-key' not in post.headers
    assert {k: v for k, v in post.headers.items() if k.startswith('x-studio-')} == {
        'x-studio-channel-group': 'default', 'x-studio-request-model': model,
        'x-studio-task-id': post.headers['x-studio-task-id'],
    }
    assert re.fullmatch(r'ff-[0-9a-f]{32}', post.headers['x-studio-task-id'])
    fields, files = _multipart_590(post)
    assert fields == {
        'model': model, 'prompt': _prompt_591(entry, len(inputs)), 'aspect_ratio': '3:2',
        'image_size': resolution.upper(), 'response_format': 'url',
    }
    for original, media, (field, filename, mime, content) in zip(inputs, originals, files, strict=True):
        assert field == 'image'
        original_digest = hashlib.sha256(original).hexdigest()
        sent_digest = hashlib.sha256(content).hexdigest()
        stored = h.store.media_record(h.pid, media['asset_id'])
        assert hashlib.sha256(Path(stored['path']).read_bytes()).hexdigest() == original_digest
        if len(original) > 26_214_400:
            assert len(content) < 25_000_000, (filename, len(content))
            assert sent_digest != original_digest
            assert mime in {'image/jpeg', 'image/webp', 'image/png'}
            with Image.open(io.BytesIO(content)) as image:
                assert image.get_format_mimetype() == mime
                image.verify()
        else:
            assert (filename, mime, sent_digest) == (media['filename'], 'image/png', original_digest)


def _assert_receipt_591(h, model, entry):
    (node_id, pending), = h.first_poll_pending or []
    assert pending['taskId'] == h.task_id
    receipt = pending['provider_task']
    assert set(receipt['slots']) == {'0'}
    assert receipt['slots']['0']['task_id'] == _UPSTREAM_TASK
    assert receipt['slots']['0']['model'] == model
    if entry == 'agent':
        assert receipt['agent_owner']['source_node_id'] == 'result'
        assert receipt['agent_owner']['op_id']
        assert h.batch['approved_count'] == h.batch['spent'] == 1
        row, = h.batch['items']
        assert row['attempts'] == 1
    else:
        assert node_id == 'result'


@pytest.mark.parametrize(('model', 'resolution', 'one_ref_entry'), [
    (_PREVIEW_591, '4k', 'browser'),
    (f'{_PREVIEW_591}-2k', '2k', 'agent'),
    (f'{_PREVIEW_591}-4k', '4k', 'browser'),
    (f'{_PREVIEW_591}-512px', '1k', 'agent'),
    (_NATIVE_591, '2k', 'browser'),
    ('nano-banana', '1k', 'agent'),
    ('nano-banana-pro', '4k', 'browser'),
    ('nano-banana-2', '2k', 'agent'),
])
@pytest.mark.parametrize('count', [1, 3], ids=['one-ref', 'three-refs'])
def test_591_soon_gemini_edits_wire_receipt_and_archive(
    soon_edits_590, request, model, resolution, one_ref_entry, count,
):
    h = soon_edits_590
    entry = one_ref_entry if count == 1 else {'agent': 'browser', 'browser': 'agent'}[one_ref_entry]
    h.result_shape = 'top-level' if count == 1 else 'nested'
    base_url = _SOON if count == 1 else 'https://api.soonstudio.ai:443'
    inputs = [_png_590('cyan')]
    if count == 3:
        inputs.extend([request.getfixturevalue('long_reference_591'), _png_590('orange')])
    originals = _setup_591(h, model, resolution, inputs, base_url=base_url)

    task = h.run(entry)

    _assert_soon_post_591(h, model, resolution, inputs, originals, entry)
    assert h.calls == [('POST', _EDIT_591), ('GET', _POLL_591), ('GET', _POLL_591), ('GET', _ASSET_591)]
    _assert_receipt_591(h, model, entry)
    h.assert_archived(task)


def test_591_soon_gemini_restart_only_gets_the_accepted_task(soon_edits_590):
    h = soon_edits_590
    h.result_shape = 'nested'
    h.interrupt = True
    inputs = [_png_590('cyan')]
    originals = _setup_591(h, _PREVIEW_591, '4k', inputs)
    h.submit_browser()
    h.forget_browser_worker()

    _assert_soon_post_591(h, _PREVIEW_591, '4k', inputs, originals, 'browser')
    assert h.calls == [('POST', _EDIT_591), ('GET', _POLL_591)]
    _assert_receipt_591(h, _PREVIEW_591, 'browser')
    h.store.close()
    h.store = ProjectStore(h.store.root, snapshot_delay=0)
    h.monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', h.store)
    h.read_browser_task(recover=True)

    h.assert_archived(h.wait_browser())
    assert h.calls == [('POST', _EDIT_591), ('GET', _POLL_591), ('GET', _POLL_591), ('GET', _ASSET_591)]


def _json_bytes_591(body):
    return json.dumps(body, ensure_ascii=False, separators=(',', ':')).encode('utf-8')


@pytest.mark.parametrize(('model', 'with_ref', 'overrides', 'legacy'), [
    pytest.param(_LITE_591, True, {}, 'native', id='lite'),
    pytest.param(_PREVIEW_591, False, {}, 'json', id='preview-no-refs'),
    pytest.param('nano-banana-pro', False, {}, 'native', id='native-no-refs'),
    pytest.param(_PREVIEW_591, True, {'model_protocols': {_PREVIEW_591: 'gemini'}}, 'native', id='explicit-protocol'),
    pytest.param('nano-banana', True, {'model_request_modes': {'nano-banana': 'openai-json'}}, 'json', id='explicit-mode'),
    pytest.param(_PREVIEW_591, True, {'base_url': _OTHER_591}, 'multipart', id='non-soon-lookalike'),
    pytest.param(_PREVIEW_591, True, {'base_url': 'https://api.soonstudio.ai:444/v1'}, 'native', id='wrong-port'),
    pytest.param(_PREVIEW_591, True, {'protocol': 'gemini'}, 'native-key', id='provider-gemini-not-openai'),
])
@pytest.mark.parametrize('entry', ['browser', 'agent'])
def test_591_unchanged_cases_match_legacy_request_bytes(soon_edits_590, entry, model, with_ref, overrides, legacy):
    h = soon_edits_590
    inputs = [_png_590('cyan')] if with_ref else []
    originals = _setup_591(h, model, '1k', inputs, **overrides)
    task = h.run(entry)
    post, = h.posts
    assert post.headers['accept'] == 'application/json'
    assert int(post.headers['content-length']) == len(post.content)
    studio_headers = {key: value for key, value in post.headers.items() if key.startswith('x-studio-')}
    base_url = overrides.get('base_url', _SOON)
    encoded = base64.b64encode(inputs[0]).decode('ascii') if with_ref else None
    prompt = _prompt_591(entry, len(inputs))
    if legacy.startswith('native'):
        actual_model = _NATIVE_591 if model == 'nano-banana-pro' else model
        expected_url = f'{base_url[:-3]}/v1beta/models/{actual_model}:generateContent'
        parts = [{'text': prompt}]
        if with_ref:
            parts.append({'inlineData': {'mimeType': 'image/png', 'data': encoded}})
        body = {
            'contents': [{'role': 'user', 'parts': parts}],
            'generationConfig': {'responseModalities': ['TEXT', 'IMAGE'],
                                 'imageConfig': {'aspectRatio': '3:2', 'imageSize': '1K'}},
        }
        if base_url == _SOON:
            # #720: soon 原生请求只多一个随机客户端任务号，用来在网关超时后取回；请求体不变。
            assert set(studio_headers) == {'x-studio-task-id'}
            assert re.fullmatch(r'ff-[0-9a-f]{32}', studio_headers['x-studio-task-id'])
        else:
            assert not studio_headers
    elif legacy == 'json':
        expected_url = f'{_SOON}/images/generations?async=true'
        body = {'model': model, 'prompt': prompt, 'response_format': 'url', 'n': 1,
                'aspect_ratio': '3:2', 'image_size': '1K', 'resolution': '1k'}
        if with_ref:
            body['image'] = ['data:image/png;base64,' + encoded]
        assert re.fullmatch(r'ff-[0-9a-f]{32}', studio_headers.pop('x-studio-task-id'))
        assert studio_headers == {'x-studio-channel-group': 'default', 'x-studio-request-model': model}
    else:
        expected_url = f'{_OTHER_591}/images/edits'
        assert not studio_headers

    assert post.url == httpx.URL(expected_url)
    if legacy == 'native-key':
        assert post.headers['x-goog-api-key'] == _KEY and 'authorization' not in post.headers
    else:
        assert post.headers['authorization'] == f'Bearer {_KEY}' and 'x-goog-api-key' not in post.headers
    if legacy != 'multipart':
        assert post.headers['content-type'] == 'application/json'
        assert post.content == _json_bytes_591(body)
    else:
        headers = Message()
        headers['Content-Type'] = post.headers['content-type']
        assert headers.get_content_type() == 'multipart/form-data'
        # HTTPX randomizes only the boundary. Keep every other byte of the legacy multipart body exact.
        reference = httpx.Request(
            'POST', expected_url, headers={'Content-Type': 'multipart/form-data; boundary=legacy-591'},
            data={'model': model, 'prompt': prompt, 'aspect_ratio': '3:2', 'image_size': '1K',
                  'resolution': '1k', 'quality': 'high'},
            files=[('image', (originals[0]['filename'], inputs[0], 'image/png'))],
        )
        assert post.content.replace(b'--' + headers.get_boundary().encode('ascii'), b'--legacy-591') == reference.read()
    assert h.calls == [('POST', post.url)]
    h.assert_archived(task)
