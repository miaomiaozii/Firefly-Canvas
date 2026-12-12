"""#585: exercise Soon H3 Fal wire and paid receipts without external I/O."""
import asyncio
import base64
import io
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import httpx
import pytest
from PIL import Image

import main
from app.services import generation
from firefly_projects import ProjectStore
from tests.test_agent_batch_400 import patch_node, status_until
from tests.test_agent_generation_failures_401 import start_batch
from tests.test_soon_async_edits_590 import (
    _ASSET_IP, _ASSET_PATH, _KEY, _MODEL, _PROMPT, _PROVIDER, _RESULT_URL,
    _multipart_590, _png_590, soon_edits_590,  # noqa: F401
)


_H3 = 'MiniMax-H3-Image'
_H3_MEDIA = 'MiniMax-h3-image:media'
_ORIGIN = 'https://api.soonstudio.ai'
_QUEUE = f'{_ORIGIN}/fal/minimax/h3-image'
_REQUEST_ID = 'offline-fal-585'
_REQUEST = f'{_QUEUE}/requests/{_REQUEST_ID}'
# Distinct query strings expose implementations that discard the returned HTTP URLs and rebuild defaults.
_STATUS = httpx.URL(f'{_REQUEST}/status?from=receipt-status')
_RESULT = httpx.URL(f'{_REQUEST}?from=receipt-result')
_CANCEL = httpx.URL(f'{_REQUEST}/cancel?from=receipt-cancel')
_ASSET = httpx.URL(f'https://{_ASSET_IP}{_ASSET_PATH}')
_LOOKALIKE = 'https://api.soonstudio.ai.lookalike.invalid'
_MINIMAX = 'https://api.minimax.cn'
_422_MSG = 'Output area must be 655360 to 20000000 pixels'
_ECHO_DATA = 'data:image/png;base64,' + base64.b64encode(b'synthetic echo to redact').decode('ascii')
_USAGE = {'input_tokens_details': {'text_tokens': 8495, 'image_tokens': 15366},
          'output_tokens_details': {'image_tokens': 16384}}
_ESTIMATED_USD = 0.1048467


@pytest.fixture
def h3_fal_585(soon_edits_590, request):
    h = soon_edits_590
    h.h3_channel = getattr(request, 'param', 'fal')
    h.h3_model = _H3_MEDIA if h.h3_channel == 'media' else _H3
    h.h3_queue = _QUEUE if h.h3_channel == 'fal' else f'{_ORIGIN}/minimax/h3-image'
    h.h3_status, h.h3_result, h.h3_cancel = (
        httpx.URL(str(url).replace(_QUEUE, h.h3_queue)) for url in (_STATUS, _RESULT, _CANCEL))
    legacy_model = h.provider['image_model_capabilities'][_MODEL]
    h.provider.update(image_models=[_H3], image_model_capabilities={
        _H3: {'arbitrary_size': True, 'resolutions': ['1k', '2k', '4k'], 'aspect_ratios': ['1:1', '3:2', '3:1', '1:3']},
        _MODEL: legacy_model,
    })
    if h.h3_channel == 'media':
        h.provider['image_models'].append(_H3_MEDIA)
        h.provider['image_model_capabilities'][_H3_MEDIA] = h.provider['image_model_capabilities'][_H3]
    h.fal_reply = {
        'status': 'IN_QUEUE', 'request_id': _REQUEST_ID,
        'status_url': str(h.h3_status.copy_with(scheme='http')),
        'response_url': str(h.h3_result.copy_with(scheme='http')),
        'cancel_url': str(h.h3_cancel.copy_with(scheme='http')),
        'queue_position': 0,
    }
    h.result_422 = False
    h.result_usage = None
    h.status_first_http_error = False
    h.status_failed = False
    h.hold_first_status = False
    h.first_status_seen = Event()
    h.release_first_status = Event()
    h.cancel_terminal_history = None
    h.cancel_put_seen = Event()
    h.hold_cancel_put = False
    h.release_cancel_put = Event()
    h.cancel_status = 307
    h.asset_rejections = 0
    h.refresh_service_unavailable = False
    asset_receive = h.receive

    async def receive(request):
        url = request.url
        if url == _ASSET:
            if h.asset_rejections:
                h.asset_rejections -= 1
                h.calls.append((request.method, url))
                assert 'authorization' not in request.headers
                return httpx.Response(403)
            return asset_receive(request)
        h.calls.append((request.method, url))
        if request.method == 'POST':
            h.posts.append(request)
            if url not in (httpx.URL(f'{h.h3_queue}/text-to-image'), httpx.URL(f'{h.h3_queue}/edit')):
                # A valid legacy reply lets RED report the protocol mismatch rather than a stub failure.
                return httpx.Response(200, json={'data': [{'b64_json': base64.b64encode(h.output).decode()}]})
            if getattr(h, 'observe_submit', False):
                with h.reopen() as reader:
                    h.before_submit = [item['provider_task']['slots']['0'] for node in reader.canvas(h.pid)['nodes']
                                       for item in node.get('pendingTasks', [])]
            if h.transport_failure == 'ambiguous':
                raise httpx.ReadTimeout('no ACK after upload', request=request)
            if h.transport_failure == 'explicit':
                return httpx.Response(422, json={'detail': [{'loc': ['body', 'image_size'], 'msg': _422_MSG}]})
            return httpx.Response(200, json=h.fal_reply)
        if (request.method, url) in {('GET', h.h3_status), ('GET', h.h3_result), ('PUT', h.h3_cancel)}:
            assert request.headers['authorization'] == f'Bearer {_KEY}'
            assert request.headers.get('x-studio-channel-group') == ('media' if h.h3_channel == 'media' else None)
            assert request.headers.get('x-studio-request-model') == ('MiniMax-h3-image' if h.h3_channel == 'media' else None)
        if request.method == 'GET' and url == h.h3_status:
            h.poll_count += 1
            if h.status_failed and (h.poll_count > 1 or not h.status_first_http_error):
                return httpx.Response(200, json={'status': 'FAILED', 'request_id': _REQUEST_ID})
            if h.poll_count == 1:
                with h.reopen() as reader:
                    h.first_poll_pending = [(node['id'], item) for node in reader.canvas(h.pid)['nodes']
                                            for item in node.get('pendingTasks', [])]
                h.first_status_seen.set()
                if h.interrupt:
                    raise asyncio.CancelledError
                if h.hold_first_status:
                    async with asyncio.timeout(10):
                        while not h.release_first_status.is_set():
                            await asyncio.sleep(0.01)
                    return httpx.Response(200, json={'status': 'COMPLETED', 'request_id': _REQUEST_ID})
                if h.status_first_http_error:
                    return httpx.Response(403, json={'error': 'mock status access unavailable'})
                return httpx.Response(200, json={'status': 'IN_PROGRESS', 'request_id': _REQUEST_ID})
            return httpx.Response(200, json={'status': 'COMPLETED', 'request_id': _REQUEST_ID})
        if request.method == 'GET' and url == h.h3_result:
            if h.refresh_service_unavailable and h.calls.count(('GET', url)) > 1:
                return httpx.Response(503)
            if h.result_422:
                return httpx.Response(422, json={'detail': [{
                    'loc': ['body', 'image_size'], 'msg': f'Value error, {_422_MSG}. Got 512x512. Bearer {_KEY}',
                    'input': _ECHO_DATA,
                }]})
            return httpx.Response(200, json={'images': [{'url': _RESULT_URL, 'content_type': 'image/png'}],
                                             'usage': h.result_usage})
        if request.method == 'PUT' and url == h.h3_cancel:
            with h.reopen() as reader:
                h.cancel_terminal_history = h.history_entry(reader)
            h.cancel_put_seen.set()
            if h.hold_cancel_put:
                async with asyncio.timeout(4):
                    while not h.release_cancel_put.is_set():
                        await asyncio.sleep(0.01)
            if h.cancel_status == 'transport-error':
                raise httpx.ReadTimeout('cancel ACK unavailable', request=request)
            # A cancellation redirect must not move paid credentials to a different origin.
            return httpx.Response(h.cancel_status, headers={'Location': 'https://receipt-585.invalid/cancel'})
        raise AssertionError(f'unexpected outbound call: {request.method} {url}')

    h.receive = receive

    def native_transport(_target, *, direct, **options):
        assert direct is False
        return httpx.AsyncClient(transport=httpx.MockTransport(h.receive), trust_env=False, **options)

    h.monkeypatch.setattr(generation, '_create_upstream_async_client', native_transport)
    h.monkeypatch.setattr(generation, 'RESPONSES_POLL_INTERVAL', 0.01)
    return h


def _submit_browser(h, *, refs=(), size='1024x1024', ratio='1:1', resolution='1k', output_format='', model=None):
    response = h.client.post(f'/api/project-library/{h.pid}/image-generation-tasks', json={
        'prompt': _PROMPT, 'routing_mode': 'manual', 'provider_id': _PROVIDER,
        'model': model or h.provider['image_models'][0], 'size': size, 'aspect_ratio': ratio, 'resolution': resolution,
        'output_format': output_format, 'reference_asset_ids': list(refs), 'result_node_id': 'result',
        'base_revision': h.revision, 'n': 1,
    })
    if response.status_code == 202:
        h.task_id = response.json()['task_id']
    return response


def _assert_h3_post(h, route):
    post, = h.posts
    assert post.url == httpx.URL(f'{h.h3_queue}/{route}'), 'Soon H3 must use its selected queue instead of OpenAI Images'
    assert post.headers['authorization'] == f'Bearer {_KEY}'
    assert post.headers['content-type'] == 'application/json'
    assert int(post.headers['content-length']) == len(post.content)
    body = json.loads(post.content)
    assert body.get('num_images', 1) == 1
    assert body.get('sync_mode', False) is False
    assert not {'model', 'size', 'n', 'response_format', 'image', 'aspect_ratio', 'quality', 'resolution'} & body.keys()
    return body


def _assert_receipt(h, *, agent=False):
    (node_id, pending), = h.first_poll_pending or []
    assert pending['taskId'] == h.task_id
    receipt = pending['provider_task']
    assert set(receipt['slots']) == {'0'}
    slot = receipt['slots']['0']
    assert slot['task_id'] == _REQUEST_ID
    assert slot['model'] == h.h3_model
    assert slot['fal'] is True
    if agent:
        assert receipt['agent_owner']['source_node_id'] == 'result'
        assert receipt['agent_owner']['op_id']
    else:
        assert node_id == 'result'


def _assert_polled(h, *, archived):
    tail = [('GET', _ASSET)] if archived else []
    assert h.calls == [('POST', h.posts[0].url), ('GET', h.h3_status), ('GET', h.h3_status), ('GET', h.h3_result), *tail]


def _assert_safe_422(*entries):
    for entry in entries:
        error = entry['error']
        assert all(term in error for term in ('422', 'image_size', _422_MSG)), error
        payload = json.dumps(entry)
        assert _KEY not in payload and _ECHO_DATA not in payload and 'data:image/' not in payload


def _references(h, count):
    specs = []
    for i in range(count):
        color = (24 + 64 * (i % 4), 30 + 64 * (i // 4 % 4), 40 + 100 * (i // 16))
        png = _png_590(color)
        record = h.store.import_media(h.pid, png, f'ref-585-{i}.png', 'image/png')
        specs.append((record['asset_id'], color, png))
    # Use request order rather than import order so accidental reordering is observable.
    return specs[::-1]


def _set_agent_h3(h):
    node = h.store.find_canvas_node(h.pid, 'result')
    patch_node(h, 'result', runSettings={**node['runSettings'], 'model': h.h3_model})


@pytest.mark.parametrize('h3_fal_585', ['fal', 'media'], indirect=True)
@pytest.mark.parametrize('endpoint', ['text-to-image', 'edit'])
def test_683_h3_selected_channel_wire_and_durable_receipt(h3_fal_585, endpoint):
    h = h3_fal_585
    if h.h3_channel == 'media':
        for action, key in (('status', 'status_url'), ('result', 'response_url'), ('cancel', 'cancel_url')):
            url = httpx.URL(h.fal_reply[key].replace('/requests/', f'/{endpoint}/requests/'))
            h.fal_reply[key] = str(url)
            setattr(h, f'h3_{action}', url.copy_with(scheme='https'))
    h.observe_submit = True
    refs = [h.reference['asset_id']] if endpoint == 'edit' else []
    response = _submit_browser(h, refs=refs, model=h.h3_model)
    assert response.status_code == 202, response.text
    task = h.wait_browser()

    body = _assert_h3_post(h, endpoint)
    post, = h.posts
    if h.h3_channel == 'media':
        assert post.headers['x-studio-channel-group'] == 'media'
        assert post.headers['x-studio-request-model'] == 'MiniMax-h3-image'
    else:
        assert 'x-studio-channel-group' not in post.headers
        assert 'x-studio-request-model' not in post.headers
    expected = {'prompt': _PROMPT, 'image_size': {'width': 1024, 'height': 1024},
                'output_format': 'png', 'num_images': 1, 'sync_mode': False}
    if refs:
        image_url, = body['image_urls']
        assert image_url.startswith('data:image/png;base64,')
        expected['image_urls'] = [image_url]
    assert body == expected
    assert post.content == json.dumps(expected, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    _assert_polled(h, archived=True)
    _assert_receipt(h)
    _, pending = h.first_poll_pending[0]
    assert pending['provider_task']['slots']['0']['channel'] == h.h3_channel
    client_id = post.headers.get('x-studio-task-id', '')
    assert re.fullmatch('ff-[0-9a-f]{32}', client_id)
    pre, = h.before_submit
    assert pre['client_task_id'] == client_id and pre['dispatching'] and not pre.get('task_id')
    with h.reopen() as reader:
        output, = h.history_entry(reader)['outputs']
        assert (output['client_task_id'], output['upstream_task_id']) == (client_id, _REQUEST_ID)
    h.assert_archived(task)
    assert b':media' not in post.content
    assert all(':' not in url.path and '%3a' not in url.raw_path.decode().casefold() for _, url in h.calls)
    assert all(':' not in part and _H3_MEDIA.casefold() not in part.casefold()
               for path in h.store.root.rglob('*') for part in path.relative_to(h.store.root).parts)


@pytest.mark.parametrize('h3_fal_585', ['fal', 'media'], indirect=True)
def test_683_h3_refreshes_expired_asset_from_original_result_without_resubmission(h3_fal_585):
    h = h3_fal_585
    h.asset_rejections = 1
    assert _submit_browser(h, model=h.h3_model).status_code == 202
    h.assert_archived(h.wait_browser())
    post, = h.posts
    assert h.calls == [('POST', post.url), ('GET', h.h3_status), ('GET', h.h3_status),
                       ('GET', h.h3_result), ('GET', _ASSET), ('GET', h.h3_status),
                       ('GET', h.h3_result), ('GET', _ASSET)]


@pytest.mark.parametrize('h3_fal_585', ['fal', 'media'], indirect=True)
def test_683_h3_manual_redownload_after_restart_never_resubmits(h3_fal_585):
    h = h3_fal_585
    h.asset_rejections = 2
    h.refresh_service_unavailable = True
    h.result_usage = _USAGE
    assert _submit_browser(h, model=h.h3_model).status_code == 202
    h.forget_browser_worker()
    with h.reopen() as reader:
        row = h.history_entry(reader)
        assert row['status'] == 'download_failed'
        assert not row.get('submission_unknown')
        assert row['h3_usage_estimate']['estimated_cost_usd'] == pytest.approx(_ESTIMATED_USD)
        history_id = row['id']
    assert h.asset_rejections == 1
    assert h.calls[-2:] == [('GET', h.h3_status), ('GET', h.h3_result)]
    h.store.close()
    h.store = ProjectStore(h.store.root, snapshot_delay=0)
    h.monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', h.store)
    h.refresh_service_unavailable = False
    h.calls.clear()
    response = h.client.post(f'/api/project-library/{h.pid}/image-result-downloads/{history_id}/redownload', json={})
    assert response.status_code == 200, response.text
    h.assert_archived(response.json())
    assert h.calls == [('GET', _ASSET), ('GET', h.h3_status), ('GET', h.h3_result), ('GET', _ASSET)]
    assert len(h.posts) == 1


def test_585_soon_h3_text_fal_wire_receipt_and_archive(h3_fal_585):
    h = h3_fal_585
    response = _submit_browser(h)
    assert response.status_code == 202, response.text
    task = h.wait_browser()

    body = _assert_h3_post(h, 'text-to-image')
    assert body['prompt'] == _PROMPT
    assert body['image_size'] == {'width': 1024, 'height': 1024}
    assert 'image_urls' not in body
    _assert_polled(h, archived=True)
    _assert_receipt(h)
    h.assert_archived(task)


def test_585_soon_h3_edit_fal_json_dimensions_and_sixteen_data_uris(h3_fal_585):
    h = h3_fal_585
    refs = _references(h, 16)
    response = _submit_browser(h, refs=[asset for asset, _, _ in refs],
                               size='', ratio='3:2', resolution='4k', output_format='webp')
    assert response.status_code == 202, response.text
    task = h.wait_browser()

    body = _assert_h3_post(h, 'edit')
    assert body['prompt'] == _PROMPT
    assert body['output_format'] == 'webp'
    geometry = body['image_size']
    assert set(geometry) == {'width', 'height'}
    width, height = geometry['width'], geometry['height']
    assert type(width) is type(height) is int
    assert 468 <= height <= width <= 7745
    assert 655360 <= width * height <= 20000000
    assert 1 / 3 <= width / height <= 3
    assert width / height == pytest.approx(3 / 2, rel=0.01)
    assert width * height >= 4096 * 2048  # A 4k request must not silently fall back to 1k/2k.
    for url, (asset, color, png) in zip(body['image_urls'], refs, strict=True):
        header, b64 = url.split(';base64,', 1)
        with Image.open(io.BytesIO(base64.b64decode(b64, validate=True))) as decoded:
            assert header == f'data:{Image.MIME[decoded.format]}'
            assert decoded.convert('RGB').getpixel((0, 0)) == pytest.approx(color, abs=4)
        assert Path(h.store.media_record(h.pid, asset)['path']).read_bytes() == png
    _assert_polled(h, archived=True)
    _assert_receipt(h)
    h.assert_archived(task)


def test_585_soon_h3_restart_reuses_durable_fal_receipt_without_post(h3_fal_585):
    h = h3_fal_585
    h.interrupt = True
    response = _submit_browser(h)
    assert response.status_code == 202, response.text
    h.forget_browser_worker()

    assert h.calls == [('POST', h.posts[0].url), ('GET', _STATUS)]
    _assert_receipt(h)
    _assert_h3_post(h, 'text-to-image')
    h.store.close()
    h.store = ProjectStore(h.store.root, snapshot_delay=0)
    h.monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', h.store)
    h.read_browser_task(recover=True)
    h.assert_archived(h.wait_browser())
    _assert_polled(h, archived=True)
    assert len(h.posts) == 1


@pytest.mark.parametrize('h3_fal_585', ['fal', 'media'], indirect=True)
def test_683_h3_definitive_submit_rejection_never_polls_or_resubmits(h3_fal_585):
    h = h3_fal_585
    h.transport_failure = 'explicit'
    assert _submit_browser(h, model=h.h3_model).status_code == 202
    task = h.wait_browser()
    _assert_h3_post(h, 'text-to-image')
    assert h.calls == [('POST', h.posts[0].url)]
    assert task['status'] == 'failed' and not task['submission_unknown']
    with h.reopen() as reader:
        history = h.history_entry(reader)
    assert history['status'] == 'failed' and not history['submission_unknown']
    assert history['h3_channel'] == h.h3_channel
    assert history['h3_usage_estimate']['estimated_cost_usd'] is None


@pytest.mark.parametrize('h3_fal_585', ['fal', 'media'], indirect=True)
@pytest.mark.parametrize('field', ['status_url', 'response_url'])
def test_683_h3_rejects_cross_channel_receipt_before_get(h3_fal_585, field):
    h = h3_fal_585
    other = _QUEUE if h.h3_channel == 'media' else f'{_ORIGIN}/minimax/h3-image'
    h.fal_reply[field] = h.fal_reply[field].replace(h.h3_queue.removeprefix('https:'), other.removeprefix('https:'))
    response = _submit_browser(h, model=h.h3_model)
    assert response.status_code == 202, response.text
    task = h.wait_browser()
    assert task['status'] == 'failed'
    assert h.calls == [('POST', h.posts[0].url)]
    assert '与原 H3 渠道不符' in task['error']
    assert '不会额外扣费' in task['error']
    h.forget_browser_worker()
    h.calls.clear()
    recovered = h.client.get(f'/api/project-library/{h.pid}/image-generation-tasks/{h.task_id}?recover=1')
    assert recovered.status_code == 200, recovered.text
    assert '与原 H3 渠道不符' in recovered.json()['recover']['error']
    assert not h.calls


@pytest.mark.parametrize(('h3_fal_585', 'legacy'), [('fal', True), ('media', False)], indirect=['h3_fal_585'])
def test_683_h3_restart_preserves_channel_and_reads_legacy_fal(h3_fal_585, legacy):
    h = h3_fal_585
    if legacy:
        attach = h.store.attach_media_generation_provider_task

        def save_legacy_h3_receipt(project_id, task_id, receipt):
            old = {**receipt, 'slots': {index: {k: v for k, v in slot.items() if k != 'channel'}
                                        for index, slot in receipt['slots'].items()}}
            return attach(project_id, task_id, old)

        h.monkeypatch.setattr(h.store, 'attach_media_generation_provider_task', save_legacy_h3_receipt)
    h.interrupt = True
    h.result_usage = _USAGE
    assert _submit_browser(h, model=h.h3_model).status_code == 202
    h.forget_browser_worker()
    (_, pending), = h.first_poll_pending
    saved = pending['provider_task']['slots']['0']
    assert ('channel' not in saved) if legacy else (saved['channel'] == 'media')
    h.store.close()
    h.store = ProjectStore(h.store.root, snapshot_delay=0)
    h.monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', h.store)
    h.read_browser_task(recover=True)
    h.assert_archived(h.wait_browser())
    _assert_polled(h, archived=True)
    with h.reopen() as reader:
        history = h.history_entry(reader)
    assert history['h3_channel'] == h.h3_channel
    assert history['h3_usage_estimate']['estimated_cost_usd'] == pytest.approx(_ESTIMATED_USD)


@pytest.mark.parametrize('h3_fal_585', ['fal', 'media'], indirect=True)
@pytest.mark.parametrize('boundary', ['submit', 'no_ack', 'status', 'result', 'manual_status', 'manual_result'])
def test_683_failure_messages_label_the_selected_channel(h3_fal_585, boundary):
    h = h3_fal_585
    if boundary in ('submit', 'no_ack'):
        h.transport_failure = 'explicit' if boundary == 'submit' else 'ambiguous'
    h.status_failed = boundary in ('status', 'manual_status')
    h.status_first_http_error = boundary.startswith('manual_')
    h.result_422 = boundary in ('result', 'manual_result')

    assert _submit_browser(h, model=h.h3_model).status_code == 202
    task = h.wait_browser()
    assert task['status'] == 'failed'
    messages = [task['error']]
    if boundary.startswith('manual_'):
        response = h.client.get(f'/api/project-library/{h.pid}/image-generation-tasks/{h.task_id}?recover=1')
        assert response.status_code == 200, response.text
        recovered = response.json()
        assert recovered['recover']['status'] == 'failed'
        messages.append(recovered['recover']['error'])
    assert len(h.posts) == 1
    with h.reopen() as reader:
        messages.append(h.history_entry(reader)['error'])
    for message in messages:
        assert f'{h.h3_channel} 渠道' in message, message
        if h.h3_channel == 'media':
            assert 'fal' not in message.casefold(), message


def test_585_soon_h3_completed_then_422_preserves_safe_detail_and_never_reposts(h3_fal_585):
    h = h3_fal_585
    h.result_422 = True
    response = _submit_browser(h, refs=[h.reference['asset_id']])
    assert response.status_code == 202, response.text
    task = h.wait_browser()

    assert task['status'] == 'failed', 'Fal COMPLETED does not mean success when response_url returns 422'
    _assert_polled(h, archived=False)
    _assert_receipt(h)
    _assert_h3_post(h, 'edit')
    with h.reopen() as reader:
        history = h.history_entry(reader)
    assert history['status'] == 'failed' and history['outputs'] == []
    _assert_safe_422(task, history)


def test_585_soon_h3_manual_recovery_result_422_is_terminal_and_safe(h3_fal_585):
    h = h3_fal_585
    h.status_first_http_error = h.result_422 = True
    response = _submit_browser(h, refs=[h.reference['asset_id']])
    assert response.status_code == 202, response.text
    initial = h.wait_browser()

    assert initial['status'] == 'failed' and initial['submission_unknown'] and initial['can_recover'], initial
    _assert_h3_post(h, 'edit')
    _assert_receipt(h)
    assert h.calls == [('POST', h.posts[0].url), ('GET', _STATUS)]
    original_history_id = initial['result']['history_record']['id']

    path = f'/api/project-library/{h.pid}/image-generation-tasks/{h.task_id}'
    response = h.client.get(path, params={'recover': 1})
    assert response.status_code == 200, response.text
    recovered = response.json()
    _assert_polled(h, archived=False)
    assert recovered['status'] == 'failed' and recovered['recover']['status'] == 'failed', recovered
    assert not recovered.get('submission_unknown') and not recovered['can_recover']
    with h.reopen() as reader:
        history = h.history_entry(reader)
    assert history['status'] == 'failed' and history['outputs'] == []
    assert history['id'] == original_history_id
    _assert_safe_422(recovered, recovered['recover'], history)
    response = h.client.get(path, params={'recover': 1})
    assert response.status_code == 200, response.text
    _assert_polled(h, archived=False)


def test_585_soon_h3_no_get_if_accepted_receipt_cannot_be_persisted(h3_fal_585):
    h = h3_fal_585
    attempted_ids = []
    attach = h.store.attach_media_generation_provider_task

    def reject_receipt(project_id, task_id, receipt):
        if any(slot.get('task_id') == _REQUEST_ID for slot in receipt['slots'].values()):
            attempted_ids.append(task_id)
            raise OSError('synthetic receipt persistence failure')
        return attach(project_id, task_id, receipt)

    h.monkeypatch.setattr(h.store, 'attach_media_generation_provider_task', reject_receipt)
    response = _submit_browser(h)
    assert response.status_code == 202, response.text
    task = h.wait_browser()

    _assert_h3_post(h, 'text-to-image')
    assert attempted_ids and set(attempted_ids) == {h.task_id}
    assert task['status'] == 'failed' and task['submission_unknown'], task
    assert h.calls == [('POST', h.posts[0].url)]


@pytest.mark.parametrize(('entry', 'cancel_url'), [
    pytest.param('browser', str(_CANCEL.copy_with(scheme='http')), id='browser-bound'),
    pytest.param('agent', str(_CANCEL.copy_with(scheme='http')), id='agent-bound'),
    pytest.param('browser', str(_CANCEL.copy_with(host='receipt-585.invalid')), id='browser-off-origin'),
    pytest.param('agent', str(_CANCEL).replace(_REQUEST_ID, 'other-fal-585'), id='agent-other-request'),
])
def test_585_soon_h3_explicit_cancel_puts_only_a_bound_receipt_once(h3_fal_585, entry, cancel_url):
    h = h3_fal_585
    h.hold_first_status = True
    h.fal_reply['cancel_url'] = cancel_url
    if entry == 'agent':
        _set_agent_h3(h)
        batch = start_batch(h, ('result',), max_retries=3)
    else:
        response = _submit_browser(h)
        assert response.status_code == 202, response.text

    assert h.first_status_seen.wait(4), h.calls
    if entry == 'agent':
        (_, pending), = h.first_poll_pending
        h.task_id = pending['taskId']
    _assert_receipt(h, agent=entry == 'agent')
    _assert_h3_post(h, 'edit' if entry == 'agent' else 'text-to-image')

    url = f'/api/project-library/{h.pid}/image-generation-tasks/{h.task_id}/cancel'
    try:
        for _ in range(2):
            response = h.client.post(url)
            assert response.status_code == 200, response.text
            assert response.json()['status'] == 'cancelled', response.text
    finally:
        h.release_first_status.set()
    if entry == 'agent':
        final = status_until(h, batch, lambda data: data['status'] in {'done', 'paused', 'stopped'})
        row, = final['items']
        assert row['attempts'] == final['spent'] == 1
    else:
        h.forget_browser_worker()
    assert h.read_browser_task(recover=True)['status'] == 'cancelled'
    with h.reopen() as reader:
        history = h.history_entry(reader)
    assert history['status'] == 'cancelled' and history['outputs'] == []
    bound = cancel_url == str(_CANCEL.copy_with(scheme='http'))
    assert h.calls == [('POST', h.posts[0].url), ('GET', _STATUS), *([('PUT', _CANCEL)] if bound else [])]
    if bound:
        assert h.cancel_terminal_history['status'] == 'cancelled'
    assert _KEY not in json.dumps(history)


@pytest.mark.parametrize('h3_fal_585', ['fal', 'media'], indirect=True)
@pytest.mark.parametrize('cancel_status', [204, 307, 503, 'transport-error', 'unbound'])
def test_684_agent_h3_cancel_copy_depends_on_bound_put_outcome(h3_fal_585, cancel_status):
    h = h3_fal_585
    _set_agent_h3(h)
    h.hold_first_status = True
    h.cancel_status = cancel_status
    if cancel_status == 'unbound':
        h.fal_reply['cancel_url'] = str(h.h3_cancel.copy_with(host='receipt-585.invalid'))
    batch = start_batch(h, ('result',), max_retries=3)
    try:
        assert h.first_status_seen.wait(4), h.calls
        (_, pending), = h.first_poll_pending
        h.task_id = pending['taskId']
        url = f'/api/project-library/{h.pid}/image-generation-tasks/{h.task_id}/cancel'
        response = h.client.post(url)
        assert response.status_code == 200, response.text
        assert h.client.post(url).json()['result'] == response.json()['result']
    finally:
        h.release_first_status.set()

    final = status_until(h, batch, lambda data: data['status'] in {'done', 'paused', 'stopped'})
    row, = final['items']
    assert row['attempts'] == final['spent'] == 1
    bound = cancel_status != 'unbound'
    assert h.calls == [('POST', h.posts[0].url), ('GET', h.h3_status), *([('PUT', h.h3_cancel)] if bound else [])]
    if bound:
        assert h.cancel_terminal_history['status'] == 'cancelled'
    expected = '任务已取消' if cancel_status == 204 else '任务已取消；仅停止本地取回，服务商可能仍会完成任务并扣费。'
    assert response.json()['result']['history_record']['error'] == expected
    status = h.client.get(f'/api/projects/{h.pid}/generate/tasks/{h.task_id}', headers={'X-Agent-Project': h.pid}).json()
    assert (status['status'], status['error'], status['result']['history_record']['error']) == ('cancelled', expected, expected)
    assert h.read_browser_task()['error'] == expected
    with h.reopen() as reader:
        history = h.history_entry(reader)
    assert (history['status'], history['error'], history['outputs']) == ('cancelled', expected, [])
    assert _KEY not in json.dumps(history)


def test_684_agent_h3_parallel_cancel_does_not_repeat_bound_put(h3_fal_585):
    h = h3_fal_585
    _set_agent_h3(h)
    h.hold_first_status = h.hold_cancel_put = True
    h.cancel_status = 204
    batch = start_batch(h, ('result',), max_retries=3)
    with ThreadPoolExecutor(max_workers=1) as requests:
        try:
            assert h.first_status_seen.wait(4), h.calls
            (_, pending), = h.first_poll_pending
            h.task_id = pending['taskId']
            url = f'/api/project-library/{h.pid}/image-generation-tasks/{h.task_id}/cancel'
            first = requests.submit(h.client.post, url)
            assert h.cancel_put_seen.wait(4), h.calls
            assert h.cancel_terminal_history['status'] == 'cancelled'
            assert h.client.post(url).status_code == 409
        finally:
            h.release_cancel_put.set()
            h.release_first_status.set()
        response = first.result(timeout=4)
    assert response.status_code == 200, response.text
    assert response.json()['result']['history_record']['error'] == '任务已取消'
    final = status_until(h, batch, lambda data: data['status'] in {'done', 'paused', 'stopped'})
    assert final['spent'] == 1
    assert h.calls == [('POST', h.posts[0].url), ('GET', _STATUS), ('PUT', _CANCEL)]


@pytest.mark.parametrize('one_cancel_status', [204, 503, 'unbound', 'already-settled'])
def test_684_agent_h3_all_unresolved_slots_must_confirm_cancel(h3_fal_585, one_cancel_status):
    h = h3_fal_585
    _set_agent_h3(h)
    node = h.store.find_canvas_node(h.pid, 'result')
    patch_node(h, 'result', runSettings={**node['runSettings'], 'count': 2})
    ids = (_REQUEST_ID, f'{_REQUEST_ID}-sibling')
    submits, polls, cancels = [], [], []
    ready, release = Event(), Event()
    settled = one_cancel_status == 'already-settled'

    async def receive(request):
        if request.method == 'POST':
            assert request.url == httpx.URL(f'{_QUEUE}/edit')
            upstream = ids[len(submits)]
            submits.append(upstream)
            reply = {k: str(v).replace(_REQUEST_ID, upstream) if isinstance(v, str) else v
                     for k, v in h.fal_reply.items()}
            if upstream == ids[0] and one_cancel_status == 'unbound':
                reply['cancel_url'] = str(_CANCEL.copy_with(host='receipt-585.invalid'))
            return httpx.Response(200, json=reply)
        if request.method == 'GET':
            if settled and request.url == _RESULT:
                return httpx.Response(200, json={'images': [{'b64_json': base64.b64encode(h.output).decode()}]})
            polls.append(request.url)
            if len(polls) == 2:
                ready.set()
            if settled and request.url == _STATUS:
                return httpx.Response(200, json={'status': 'COMPLETED', 'request_id': ids[0]})
            while not release.is_set():
                await asyncio.sleep(0.01)
            raise AssertionError('hold the unresolved polls until cancelled')
        assert request.method == 'PUT'
        index = [str(_CANCEL).replace(_REQUEST_ID, upstream) for upstream in ids].index(str(request.url))
        cancels.append(index)
        with h.reopen() as reader:
            assert h.history_entry(reader)['status'] == 'cancelled'
        return httpx.Response(503 if index == 0 and one_cancel_status != 204 else 204)

    h.receive = receive
    batch = start_batch(h, ('result',), max_retries=3)
    try:
        assert ready.wait(4), (submits, polls)
        deadline = time.monotonic() + 4
        while True:
            with h.reopen() as reader:
                pending, = [item for node in reader.canvas(h.pid)['nodes'] for item in node.get('pendingTasks', [])]
            slots = pending['provider_task']['slots']
            assert len(slots) == 2
            if not settled or any(slot.get('settled') for slot in slots.values()):
                break
            assert time.monotonic() < deadline, slots
            time.sleep(0.02)
        h.task_id = pending['taskId']
        response = h.client.post(f'/api/project-library/{h.pid}/image-generation-tasks/{h.task_id}/cancel')
        assert response.status_code == 200, response.text
    finally:
        release.set()
    final = status_until(h, batch, lambda data: data['status'] in {'done', 'paused', 'stopped'})
    row, = final['items']
    assert (row['attempts'], final['spent']) == (1, 2)
    assert submits == list(ids)
    assert {str(url) for url in polls} == {str(_STATUS).replace(_REQUEST_ID, upstream) for upstream in ids}
    assert sorted(cancels) == ([1] if settled or one_cancel_status == 'unbound' else [0, 1])
    expected = ('任务已取消' if settled or one_cancel_status == 204
                else '任务已取消；仅停止本地取回，服务商可能仍会完成任务并扣费。')
    assert response.json()['result']['history_record']['error'] == expected
    with h.reopen() as reader:
        history = h.history_entry(reader)
        assert history['error'] == expected
        assert len(history['outputs']) == int(settled)


def test_585_soon_h3_agent_approval_persists_owner_before_poll(h3_fal_585):
    h = h3_fal_585
    _set_agent_h3(h)
    task = h.run('agent')

    body = _assert_h3_post(h, 'edit')
    assert _PROMPT in body['prompt']
    assert len(body['image_urls']) == 1 and body['image_urls'][0].startswith('data:image/')
    _assert_polled(h, archived=True)
    _assert_receipt(h, agent=True)
    h.assert_archived(task)
    row, = h.batch['items']
    assert row['attempts'] == h.batch['approved_count'] == h.batch['spent'] == 1


@pytest.mark.parametrize('h3_fal_585', ['fal', 'media'], indirect=True)
def test_683_h3_agent_single_approval_and_expired_asset_retrieval(h3_fal_585):
    h = h3_fal_585
    _set_agent_h3(h)
    h.result_usage = _USAGE
    h.asset_rejections = 1
    task = h.run('agent')
    _assert_h3_post(h, 'edit')
    _assert_receipt(h, agent=True)
    h.assert_archived(task)
    row, = h.batch['items']
    assert row['attempts'] == h.batch['approved_count'] == h.batch['spent'] == 1
    assert h.calls == [('POST', h.posts[0].url), ('GET', h.h3_status), ('GET', h.h3_status),
                       ('GET', h.h3_result), ('GET', _ASSET), ('GET', h.h3_status),
                       ('GET', h.h3_result), ('GET', _ASSET)]
    with h.reopen() as reader:
        record = h.history_entry(reader)
        assert record['h3_channel'] == h.h3_channel
        assert record['h3_usage_estimate']['estimated_cost_usd'] == pytest.approx(_ESTIMATED_USD)


def test_585_soon_h3_agent_unknown_submit_is_not_replayed_with_retry_budget(h3_fal_585):
    h = h3_fal_585
    _set_agent_h3(h)
    h.transport_failure = 'ambiguous'
    task = h.run('agent')

    _assert_h3_post(h, 'edit')
    assert h.calls == [('POST', h.posts[0].url)]
    assert task['status'] == 'failed', task
    row, = h.batch['items']
    assert row['attempts'] == h.batch['spent'] == 1
    with h.reopen() as reader:
        history = h.history_entry(reader)
    assert history['replay_safe'] is history['automatic_retry'] is False


def test_585_soon_h3_off_origin_receipt_does_not_query_or_repost(h3_fal_585):
    h = h3_fal_585
    h.fal_reply['status_url'] = str(_STATUS.copy_with(scheme='http', host='receipt-585.invalid'))
    response = _submit_browser(h)
    assert response.status_code == 202, response.text
    task = h.wait_browser()

    _assert_h3_post(h, 'text-to-image')
    assert h.calls == [('POST', h.posts[0].url)]
    assert task['status'] == 'failed', task


def test_585_soon_h3_minimum_geometry_when_1k_portrait_is_too_small(h3_fal_585):
    h = h3_fal_585
    response = _submit_browser(h, size='', ratio='1:3', resolution='1k')
    assert response.status_code == 202, response.text
    task = h.wait_browser()

    body = _assert_h3_post(h, 'text-to-image')
    width, height = body['image_size']['width'], body['image_size']['height']
    assert type(width) is type(height) is int
    assert 468 <= width < height <= 7745
    assert 655360 <= width * height < 1024 * 1024
    assert 1 / 3 <= width / height <= 0.34
    _assert_polled(h, archived=True)
    h.assert_archived(task)


@pytest.mark.parametrize(('size', 'ratio', 'resolution'), [
    pytest.param('809x809', '1:1', '1k', id='area-below-minimum'),
    pytest.param('4473x4473', '1:1', '4k', id='area-above-maximum'),
    pytest.param('3072x1023', '3:1', '2k', id='geometry-wider-than-three-to-one'),
])
def test_585_soon_h3_rejects_invalid_geometry_before_wire(h3_fal_585, size, ratio, resolution):
    h = h3_fal_585
    response = _submit_browser(h, size=size, ratio=ratio, resolution=resolution)
    assert response.status_code == 400, response.text
    assert 'size' in response.json()['detail']['incompatible_parameters']
    assert not h.calls


def test_585_soon_h3_seventeenth_reference_does_not_dispatch(h3_fal_585):
    h = h3_fal_585
    response = _submit_browser(h, refs=[asset for asset, _, _ in _references(h, 17)])
    assert response.status_code == 400, response.text
    assert 'reference_count' in response.json()['detail']['incompatible_parameters']
    assert not h.calls


def test_585_native_minimax_h3_keeps_its_own_json_contract(h3_fal_585):
    h = h3_fal_585
    h.provider.update(base_url=_MINIMAX, protocol='minimax')
    response = _submit_browser(h)
    assert response.status_code == 202, response.text
    task = h.wait_browser()

    post, = h.posts
    assert h.calls == [('POST', httpx.URL(f'{_MINIMAX}/v1/images/generations'))]
    assert post.headers['authorization'] == f'Bearer {_KEY}'
    assert json.loads(post.content) == {
        'model': _H3, 'prompt': _PROMPT, 'n': 1, 'size': 'auto', 'area': '1K',
        'output_format': 'png', 'response_format': 'url', 'aspect_ratio': '1:1',
    }
    h.assert_archived(task)


@pytest.mark.parametrize(('origin', 'model', 'query'), [
    pytest.param(_LOOKALIKE, _H3, '', id='h3-lookalike-host'),
    pytest.param(_ORIGIN, _MODEL, '?async=true', id='soon-other-model'),
])
def test_585_other_openai_edits_keep_legacy_multipart(h3_fal_585, origin, model, query):
    h = h3_fal_585
    h.provider.update(base_url=f'{origin}/v1', image_models=[model])
    response = _submit_browser(h, refs=[h.reference['asset_id']])
    assert response.status_code == 202, response.text
    task = h.wait_browser()

    post, = h.posts
    assert h.calls == [('POST', httpx.URL(f'{origin}/v1/images/edits{query}'))]
    assert post.headers['authorization'] == f'Bearer {_KEY}'
    fields, files = _multipart_590(post)
    assert fields['model'] == model and fields['prompt'] == _PROMPT
    assert files == [('image', h.reference['filename'], 'image/png', h.reference_bytes)]
    h.assert_archived(task)
