"""#705: native NB3 archive provenance must describe validated, unchanged bytes."""
import asyncio
import base64
import hashlib
import io
import json
import os
import threading
from pathlib import Path

import httpx
import pytest
from PIL import Image

from tests.test_gemini_markdown_project_698 import (
    _FIRST,
    _FIRST_PATH,
    _SECOND,
    _SECOND_PATH,
    _assert_credential_free_gets,
    _assert_history_geometry,
    native_markdown_project_698,  # noqa: F401
)
from tests.test_result_download_proxy_682 import _pending_receipt, _restart, _wait
from tests.test_soon_async_edits_590 import (
    _KEY, _POLL_PATH, _PROMPT, _PROVIDER, _multipart_590, soon_edits_590,  # noqa: F401
)


_NB3 = 'gemini-nano-banana-3'
_SUFFIX = {'jpeg': '.jpg', 'png': '.png', 'webp': '.webp'}


def _image(fmt, color='purple'):
    data = io.BytesIO()
    with Image.new('RGB', (13, 11), color) as image:
        image.save(data, fmt.upper())
    return data.getvalue()


def _inline(data, declared):
    return {'inlineData': {'mimeType': declared, 'data': base64.b64encode(data).decode('ascii')}}


def _inline_body(*parts):
    return {'candidates': [{'content': {'parts': list(parts)}, 'finishReason': 'STOP'}]}


def _install_nb3_format_provider_705(offline, *, model=_NB3, protocol='gemini', body=None, response_bytes=None):
    offline.provider.update(image_models=[model], image_model_capabilities={}, model_protocols={model: protocol})
    path = f'/v1beta/models/{model}:generateContent' if protocol == 'gemini' else '/v1/images/generations'

    def receive(request):
        assert request.method == 'POST' and request.url.path == path
        assert request.url.host == 'api.soonstudio.ai' and request.headers['authorization'] == f'Bearer {_KEY}'
        offline.posts.append(request)
        if response_bytes is not None:
            return httpx.Response(200, content=response_bytes, headers={'content-type': 'application/json'})
        return httpx.Response(200, json=body)

    offline.receive = receive


def _submit_nb3_format_705(h, requested=None, *, model=_NB3, count=1, reference=False, wait=True):
    response = h.client.post(f'/api/project-library/{h.pid}/image-generation-tasks', json={
        'prompt': _PROMPT, 'routing_mode': 'manual', 'provider_id': _PROVIDER, 'model': model,
        'size': '1024x1024', 'aspect_ratio': '1:1', 'resolution': '1k',
        'reference_asset_ids': [h.reference['asset_id']] if reference else [],
        'result_node_id': 'result', 'base_revision': h.revision, 'n': count,
        **({'output_format': requested} if requested else {}),
    })
    assert response.status_code == 202, response.text
    h.task_id = response.json()['task_id']
    if not wait:
        return None
    if count > 1:
        return _wait(h, statuses=('succeeded', 'partial_failed', 'failed', 'download_failed'))
    return _wait(h)


@pytest.mark.parametrize('known_length,fmt,with_ref,other_gateway', [
    (True, 'png', False, False), (False, 'webp', True, False), (True, 'png', True, True),
])
def test_711_native_progress_while_response_is_in_flight(
        soon_edits_590, tmp_path, known_length, fmt, with_ref, other_gateway):
    import main
    from app.services import receive_estimates

    h = soon_edits_590
    h.monkeypatch.setattr(main, 'DATA_DIR', str(tmp_path))
    if other_gateway:
        h.provider['base_url'] = 'https://gemini-gateway.invalid/v1'
    h.provider.update(image_models=[_NB3], image_model_capabilities={}, model_protocols={_NB3: 'gemini'})
    # 用合法 JSON 空白撑大实体，不依赖大图解码时间或轮询恰好落在哪个分块。
    mb = 1024 * 1024
    payload = b' ' * (2 * mb) + json.dumps(_inline_body(_inline(_image(fmt), 'image/' + fmt))).encode()
    arrived = [threading.Event() for _ in range(3)]
    release = [threading.Event() for _ in arrived]

    class NativeBody(httpx.AsyncByteStream):
        async def __aiter__(self):
            for i, gate in enumerate(release):
                arrived[i].set()
                assert await asyncio.to_thread(gate.wait, 10)
                yield payload[i * mb:(i + 1) * mb]

    async def receive(request):
        h.posts.append(request)
        if trace := request.extensions.get('trace'):
            await trace('http11.send_request_body.complete', {})
        headers = {'Content-Length': str(len(payload))} if known_length else {}
        return httpx.Response(200, headers=headers, stream=NativeBody())

    h.receive = receive
    request = {
        'prompt': _PROMPT, 'routing_mode': 'manual', 'provider_id': _PROVIDER, 'model': _NB3,
        'size': '8192x8192', 'aspect_ratio': '1:1', 'resolution': '8k', 'output_format': fmt,
        'reference_asset_ids': [h.reference['asset_id']] if with_ref else [],
        'result_node_id': 'result', 'base_revision': h.revision, 'n': 1,
    }
    key = receive_estimates.key('native', _PROVIDER, _NB3, main.ProjectImageGenerationRequest(**request).model_dump())
    # #771：让两次实收相差偶数字节，精确区分原生 JSON、解码图片与重复采样的中位数。
    previous = len(payload) + 2 * mb
    receive_estimates.record_success(main.DATA_DIR, key, previous)
    response = h.client.post(f'/api/project-library/{h.pid}/image-generation-tasks', json=request)
    assert response.status_code == 202, response.text
    h.task_id = response.json()['task_id']
    samples = []
    try:
        for seen, gate in zip(arrived, release):
            assert seen.wait(10), h.read_browser_task()
            samples.append(h.read_browser_task()['progress'])
            gate.set()
    finally:
        for gate in release:
            gate.set()
    task = h.wait_browser()
    assert task['status'] == 'succeeded', task.get('error')
    [post] = h.posts
    assert post.method == 'POST' and post.url.path.endswith(':generateContent')
    assert [p['phase'] for p in samples] == ['provider_generating', 'receiving', 'receiving']
    assert samples[0]['candidate_phases'] == ['provider_generating']
    assert 'estimated_bytes' not in samples[0]
    assert [p['bytes_done'] for p in samples[1:]] == [mb, 2 * mb]
    for p in samples[1:]:
        assert p['candidate_phases'] == ['receiving']
        assert p['bytes_total'] == (len(payload) if known_length else 0)
        if known_length:
            assert 'estimated_bytes' not in p
        else:
            assert p['estimated_bytes'] == previous
    assert receive_estimates.lookup_bytes(main.DATA_DIR, key) == (previous + len(payload)) // 2


def test_783_native_batch_scales_other_size_before_rounding(soon_edits_590, tmp_path):
    import main
    from app.routers import api_project_library as library
    from app.services import receive_estimates as sizes

    h = soon_edits_590
    h.monkeypatch.setattr(main, 'DATA_DIR', str(tmp_path))
    previous = sizes.key('native', _PROVIDER, _NB3, {'size': '2048x2048', 'output_format': 'png'})
    sizes.record_success(tmp_path, previous, 8_000_002)
    seen = []
    update = library.update_project_image_task_progress

    def observe(task_id, phase, **details):
        if details.get('native_response') and phase == 'receiving':
            seen.append((details.get('bytes_total'), details.get('estimated_bytes')))
        update(task_id, phase, **details)

    h.monkeypatch.setattr(library, 'update_project_image_task_progress', observe)
    payload = json.dumps(_inline_body(_inline(_image('png'), 'image/png'))).encode()
    _install_nb3_format_provider_705(h)

    def receive(request):
        h.posts.append(request)
        return httpx.Response(200, stream=httpx.ByteStream(payload))

    h.receive = receive
    task = _submit_nb3_format_705(h, 'png', count=2)
    assert task['status'] == 'succeeded', task.get('error')
    assert len(h.posts) == 2
    assert set(seen) == {(0, 4_000_001)}
    next_size = sizes.key('native', _PROVIDER, _NB3, {'size': '2048x1024', 'output_format': 'png'})
    assert sizes.lookup_bytes(tmp_path, next_size) == 2 * len(payload)


def _assert_cold_archive(h, expected, *, requested, status='succeeded', evidence=None):
    _restart(h)
    task = h.read_browser_task()
    assert task['status'] == status, task.get('error')
    with h.reopen() as reader:
        row = h.history_entry(reader)
        assert row['status'] == status
        node = reader.find_canvas_node(h.pid, 'result')
        outputs = row['outputs']
        assert len(outputs) == len(expected)
        images = {item['output_id']: item for item in node['images']}
        durable = {item['output_id']: item for item in task['result']['image_items']}
        records = []
        for output, (actual, original) in zip(outputs, expected, strict=True):
            asset = reader.media_record(h.pid, output['asset_id'])
            archived = Path(asset['path'])
            assert archived.read_bytes() == original
            assert {Path(item).suffix for item in (archived, asset['name'], output['name'])} == {_SUFFIX[actual]}
            assert asset['mime_type'] == f'image/{actual}'
            with Image.open(archived) as image:
                assert image.format == actual.upper()
                image.load()
                dimensions = image.size
            digest = hashlib.sha256(original).hexdigest()
            assert asset['sha256'] == digest and asset['size'] == len(original)
            for item in (output, images[output['output_id']], durable[output['output_id']]):
                assert item['asset_id'] == asset['asset_id']
                assert (item['natural_w'], item['natural_h']) == dimensions
                if requested is None:
                    assert not {'requested_format', 'actual_format'} & item.keys()
                else:
                    assert (item.get('requested_format'), item.get('actual_format')) == (requested, actual)
            records.append({'requested_format': requested, 'actual_format': actual, 'mime_type': asset['mime_type'],
                            'extension': archived.suffix, 'bytes': len(original), 'sha256': digest,
                            'width': dimensions[0], 'height': dimensions[1]})
    if evidence and (directory := os.getenv('FF_A705_ARCHIVE_EVIDENCE_DIR')):
        path = Path(directory)
        path.mkdir(parents=True, exist_ok=True)
        (path / f'{evidence}.json').write_text(json.dumps(records, indent=2) + '\n', encoding='utf-8')
    return row


@pytest.mark.parametrize(('selection', 'requested', 'results'), [
    pytest.param('png', 'png', [('png', 'image/jpeg')], id='true-png-wrong-mime'),
    pytest.param('webp', 'webp', [('webp', 'image/png'), ('jpeg', 'image/webp')], id='per-output-webp-and-jpeg'),
    pytest.param(None, 'jpeg', [('jpeg', 'image/jpeg')], id='implicit-jpeg'),
])
def test_705_native_inline_format_is_validated_and_persisted(soon_edits_590, selection, requested, results):
    h = soon_edits_590
    originals = [(actual, _image(actual)) for actual, _ in results]
    _install_nb3_format_provider_705(h, body=_inline_body(*(_inline(data, declared) for (_, data), (_, declared) in zip(originals, results))))
    task = _submit_nb3_format_705(h, selection)
    assert task['status'] == 'succeeded', task.get('error')
    row = _assert_cold_archive(h, originals, requested=requested,
                               evidence='synthetic-true-png' if selection == 'png' else None)
    _assert_history_geometry(row)
    assert len(h.posts) == 1


@pytest.mark.parametrize(('model', 'protocol'), [
    pytest.param('gemini-nano-banana-2.1', 'gemini', id='unrelated-native-model'),
    pytest.param(_NB3, 'openai', id='non-native-nb3-route'),
])
def test_705_other_routes_do_not_expose_nb3_format_provenance(soon_edits_590, model, protocol):
    h = soon_edits_590
    data = _image('jpeg')
    body = (_inline_body(_inline(data, 'image/png')) if protocol == 'gemini'
            else {'data': [{'b64_json': base64.b64encode(data).decode('ascii'), 'mime_type': 'image/png'}]})
    _install_nb3_format_provider_705(h, model=model, protocol=protocol, body={**body, 'requested_format': 'png', 'actual_format': 'webp'})
    task = _submit_nb3_format_705(h, model=model)
    assert task['status'] == 'succeeded', task.get('error')
    _assert_cold_archive(h, [('jpeg', data)], requested=None)


@pytest.mark.parametrize('selection', [None, 'jpeg', 'png', 'webp'])
def test_705_soon_nb3_reference_edit_preserves_multipart_and_validates_result(soon_edits_590, selection):
    h = soon_edits_590
    h.provider.update(image_models=[_NB3], image_model_capabilities={})
    h.output = _image('jpeg')
    task = _submit_nb3_format_705(h, selection, reference=True)
    assert task['status'] == 'succeeded', task.get('error')
    post, = h.posts
    assert str(post.url) == 'https://api.soonstudio.ai/v1/images/edits?async=true'
    fields, files = _multipart_590(post)
    assert fields == {'model': _NB3, 'prompt': _PROMPT, 'aspect_ratio': '1:1', 'image_size': '1K',
                      'response_format': 'url'}
    assert files == [('image', h.reference['filename'], 'image/png', h.reference_bytes)]
    _assert_cold_archive(h, [('jpeg', h.output)], requested=selection or 'jpeg')


def test_705_soon_nb3_reference_receipt_recovers_actual_format_without_resubmission(soon_edits_590):
    h = soon_edits_590
    h.provider.update(image_models=[_NB3], image_model_capabilities={})
    h.output = _image('png')
    h.result_shape = 'nested'
    h.interrupt = True
    _submit_nb3_format_705(h, reference=True, wait=False)
    h.forget_browser_worker()
    post, = h.posts
    poll = ('GET', httpx.URL(f'https://api.soonstudio.ai{_POLL_PATH}'))
    assert h.calls == [('POST', post.url), poll]
    slot = _pending_receipt(h)['slots']['0']
    assert slot['soon_reference_edit'] is True and 'requested_format' not in slot
    _restart(h)
    h.read_browser_task(recover=True)
    assert _wait(h)['status'] == 'succeeded'
    _assert_cold_archive(h, [('png', h.output)], requested='jpeg')
    assert len(h.posts) == 1 and h.calls[2] == poll


def test_705_native_url_format_survives_restart_and_retrieval(native_markdown_project_698):
    h = native_markdown_project_698
    first, second = _image('jpeg', 'red'), _image('png', 'blue')
    h.origin.images.update({_FIRST_PATH: first, _SECOND_PATH: second})
    h.markdown = f'![first]({_FIRST}) ![second]({_SECOND})'
    h.origin.unavailable = True
    task = _submit_nb3_format_705(h, 'png')
    assert task['status'] == 'download_failed', task.get('error')
    assert not task.get('submission_unknown')
    history_id = task['download']['history_id']
    path = f'/api/project-library/{h.pid}/image-result-downloads/{history_id}'
    _restart(h)
    status = h.client.get(path)
    assert status.status_code == 200 and status.json()['status'] == 'download_failed', status.text
    assert len(h.posts) == 1

    h.origin.unavailable = False
    h.origin.redirect = True
    downgrade = h.client.post(f'{path}/redownload')
    assert downgrade.status_code == 200 and downgrade.json()['status'] == 'download_failed', downgrade.text
    assert set(h.resolved) == {_FIRST, _SECOND}, 'restart must retain the HTTPS-only requirement'

    h.origin.redirect = False
    result = h.client.post(f'{path}/redownload')
    assert result.status_code == 200, result.text
    task = _wait(h)
    assert task['status'] == 'succeeded', task.get('error')
    row = _assert_cold_archive(h, [('jpeg', first), ('png', second)], requested='png', evidence='url-retrieval')
    assert row['id'] == history_id
    _assert_history_geometry(row)
    _assert_credential_free_gets(h)
    assert len(h.posts) == 1


def test_705_partial_retry_reuses_original_selection(soon_edits_590):
    h = soon_edits_590
    first, second = _image('png', 'red'), _image('jpeg', 'blue')
    _install_nb3_format_provider_705(h, body=_inline_body(_inline(first, 'image/png')))
    accepted = h.receive

    def receive(request):
        response = accepted(request)
        if len(h.posts) == 2:
            return httpx.Response(400, json={'error': {
                'code': 'invalid_size', 'message': 'Invalid image size: use a supported size',
            }})
        if len(h.posts) == 3:
            return httpx.Response(200, json=_inline_body(_inline(second, 'image/png')))
        return response

    h.receive = receive
    task = _submit_nb3_format_705(h, 'png', count=2)
    assert task['status'] == 'partial_failed', task.get('error')
    original_task_id = h.task_id
    original = _assert_cold_archive(h, [('png', first)], requested='png', status='partial_failed')

    retry = h.client.post(f'/api/project-library/{h.pid}/image-generation-tasks/{original_task_id}/retry')
    assert retry.status_code == 202, retry.text
    h.task_id = retry.json()['task_id']
    assert h.task_id != original_task_id
    assert _wait(h)['status'] == 'succeeded'
    retried = _assert_cold_archive(h, [('jpeg', second)], requested='png')
    assert len(h.posts) == 3 and retried['id'] != original['id']
    with h.reopen() as reader:
        assert original in reader.canvas(h.pid)['history']


def test_705_private_f1_png_request_archives_real_jpeg(soon_edits_590):
    source = os.getenv('FF_A705_F1_DIR')
    if not source:
        pytest.skip('Private offline F1 replay requires FF_A705_F1_DIR')
    h = soon_edits_590
    source = Path(source)
    request = json.loads((source / 'F1.request.json').read_text(encoding='utf-8-sig'))
    assert request['generationConfig']['responseFormat']['image']['mimeType'] == 'IMAGE_PNG'
    _install_nb3_format_provider_705(h, response_bytes=(source / 'F1.response.json').read_bytes())
    task = _submit_nb3_format_705(h, 'png')
    assert task['status'] == 'succeeded', task.get('error')
    row = _assert_cold_archive(h, [('jpeg', (source / 'F1.image.jpeg').read_bytes())], requested='png', evidence='F1')
    _assert_history_geometry(row)
    assert len(h.posts) == 1
