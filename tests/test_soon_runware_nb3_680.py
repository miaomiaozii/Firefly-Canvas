"""#680: Nano Banana 3 on Soon's Runware channel, with a fake HTTP layer and no external I/O."""
import asyncio
import base64
import copy
import io
import json
import uuid
from pathlib import Path

import httpx
import pytest
from fastapi import HTTPException
from PIL import Image, PngImagePlugin

import main
from app.core import (
    extract_images, normalize_image_model_capabilities, normalize_provider, route_configured_image_generation,
)
from app.routers import api_project_library
from app.services import agent_image_settings, generation, soon_runware
from app.services.agent_image_specs import agent_image_wire_fields
from app.services.agent_model_catalog import list_agent_image_models
from app.services.generation_failures import describe_failure
from app.services.model_specs import load_specs
from firefly_generation import ImageGenerationRequest, ModelRoutingError
from firefly_projects import ProjectStore
from tests.test_agent_batch_400 import patch_node
from tests.test_soon_async_edits_590 import (
    _ASSET_IP, _ASSET_PATH, _KEY, _MODEL, _PROMPT, _PROVIDER, _RESULT_URL,
    _png_590, soon_edits_590,  # noqa: F401
)


_NB3 = 'runware/google-gemini-nano-banana-3'
_ORIGIN = 'https://api.soonstudio.ai'
_SUBMIT = httpx.URL(f'{_ORIGIN}/runware/v1')
_ASSET = httpx.URL(f'https://{_ASSET_IP}{_ASSET_PATH}')
_RATIOS = ('1:1', '16:9', '9:16', '4:3', '3:4', '3:2', '2:3', '4:5', '5:4', '21:9', '4:1', '1:4', '8:1', '1:8')
_NOT_FOUND = {'error': {'type': 'runware_task_not_found', 'code': 'runware_task_not_found',
                        'message': 'Task not found.'}}


def _query(task_uuid):
    return httpx.URL(f'{_ORIGIN}/runware/requests/{task_uuid}')


def _item(task_uuid, **fields):
    return {'taskType': 'imageInference', 'taskUUID': task_uuid, **fields}


def _http(code, body):
    return lambda task_uuid: httpx.Response(code, json=body(task_uuid) if callable(body) else body)


def _raise(error):
    def reply(_task_uuid):
        raise error('synthetic transport failure')
    return reply


_ACK = _http(200, lambda task: {'data': [_item(task)]})
_PROCESSING = _http(200, lambda task: {'status': 'processing', 'data': [_item(task)]})
_SUCCESS = _http(200, lambda task: {'status': 'success', 'data': [_item(task, imageURL=_RESULT_URL, cost=0.0336)]})
_MISSING = _http(404, _NOT_FOUND)
_SIZE_REJECTION = _http(413, {'error': {'message': f'gateway body too large; Bearer {_KEY}'}})
_ROUTE_REJECTION = _http(404, {'error': {'message': f'route not found; Bearer {_KEY}'}})


def _errors(task, message='Content was blocked'):
    return [{'code': 'contentModeration', 'message': f'{message} Bearer {_KEY}', 'taskUUID': task}]


@pytest.fixture
def nb3_680(soon_edits_590):
    h = soon_edits_590
    legacy = h.provider['image_model_capabilities'][_MODEL]
    h.provider.update(base_url=_ORIGIN, image_models=[_NB3, _MODEL])
    # Use the real settings normalization: users only add the model id.
    h.provider['image_model_capabilities'] = normalize_image_model_capabilities(
        {_MODEL: legacy}, h.provider['image_models'], h.provider)
    h.post_reply = _ACK
    h.replies = [_PROCESSING, _SUCCESS]
    h.task_uuid = None
    h.pending_at_post = None
    h.receipts = []
    attach = h.store.attach_media_generation_provider_task

    def observe_receipt(project_id, task_id, receipt):
        h.receipts.append(copy.deepcopy(receipt))
        return attach(project_id, task_id, receipt)

    h.monkeypatch.setattr(h.store, 'attach_media_generation_provider_task', observe_receipt)
    other_receive = h.receive

    async def receive(request):
        if not request.url.path.startswith('/runware/'):
            return other_receive(request)
        h.calls.append((request.method, request.url))
        if request.method == 'POST':
            assert request.url == _SUBMIT
            h.posts.append(request)
            task, = json.loads(request.content)
            h.task_uuid = task['taskUUID']
            # Independent reader: only what is already durable when the paid request leaves.
            with h.reopen() as reader:
                h.pending_at_post = [(node['id'], item) for node in reader.canvas(h.pid)['nodes']
                                     for item in node.get('pendingTasks', [])]
            return h.post_reply(h.task_uuid)
        assert request.method == 'GET' and request.url == _query(h.task_uuid)
        assert request.headers['authorization'] == f'Bearer {_KEY}'
        assert request.headers['x-studio-channel-group'] == 'runware'
        h.poll_count += 1
        return h.replies[min(h.poll_count, len(h.replies)) - 1](h.task_uuid)

    h.receive = receive
    h.monkeypatch.setattr(generation, 'RESPONSES_POLL_INTERVAL', 0.01)
    yield h
    with main.CANVAS_TASK_LOCK:
        for task_id, task in list(main.CANVAS_TASKS.items()):
            if task.get('project_id') == h.pid:
                main.CANVAS_TASKS.pop(task_id)


def _nb3_submit(h, *, refs=(), size='1024x1024', ratio='1:1', resolution='1k', output_format='', prompt=_PROMPT):
    response = h.client.post(f'/api/project-library/{h.pid}/image-generation-tasks', json={
        'prompt': prompt, 'routing_mode': 'manual', 'provider_id': _PROVIDER,
        'model': h.provider['image_models'][0], 'size': size, 'aspect_ratio': ratio, 'resolution': resolution,
        'output_format': output_format, 'reference_asset_ids': list(refs), 'result_node_id': 'result',
        'base_revision': h.revision, 'n': 1,
    })
    if response.status_code == 202:
        h.task_id = response.json()['task_id']
    return response


def _nb3_run(h, **options):
    response = _nb3_submit(h, **options)
    assert response.status_code == 202, response.text
    return h.wait_browser()


def _history(h):
    with h.reopen() as reader:
        return h.history_entry(reader)


def _wire(h, *, gets, archived):
    return [('POST', _SUBMIT), *[('GET', _query(h.task_uuid))] * gets, *([('GET', _ASSET)] if archived else [])]


def _body(h):
    post, = h.posts
    task, = json.loads(post.content)
    return task


def _set_agent_nb3(h, **settings):
    node = h.store.find_canvas_node(h.pid, 'result')
    patch_node(h, 'result', runSettings={**node['runSettings'], 'model': _NB3, **settings})


def test_680_text_to_image_wire_and_task_uuid_is_durable_before_post(nb3_680):
    h = nb3_680
    task = _nb3_run(h)

    post, = h.posts
    assert post.url == _SUBMIT
    assert post.headers['authorization'] == f'Bearer {_KEY}'
    assert post.headers['content-type'] == 'application/json'
    assert post.headers['x-studio-channel-group'] == 'runware'
    assert post.headers['x-studio-request-model'] == 'runware/*'
    body = json.loads(post.content)
    task_uuid = body[0]['taskUUID']
    assert uuid.UUID(task_uuid).version == 4
    # Exact body: no settings, search or other capability switches ride along.
    assert body == [{
        'taskType': 'imageInference', 'taskUUID': task_uuid, 'model': 'google:gemini-nano-banana@3',
        'positivePrompt': _PROMPT, 'width': 1024, 'height': 1024, 'outputFormat': 'PNG',
        'includeCost': True, 'deliveryMethod': 'async',
    }]
    (node_id, pending), = h.pending_at_post
    assert node_id == 'result' and pending['taskId'] == h.task_id
    slot = pending['provider_task']['slots']['0']
    assert slot['task_id'] == task_uuid and slot['model'] == _NB3 and slot['soon_runware'] is True
    assert 'fal' not in slot
    assert h.calls == _wire(h, gets=2, archived=True)
    h.assert_archived(task)
    with h.reopen() as reader:
        history = h.history_entry(reader)
        assert history['cost'] == 0.0336 and history['cost_channel'] == 'soon_runware' and 'cost_unit' not in history
        output, = history['outputs']
        assert output['client_task_id'] == task_uuid


@pytest.mark.parametrize('post_reply', [
    pytest.param(_raise(httpx.ReadTimeout), id='read-timeout'),
    pytest.param(_http(429, {'error': {'message': 'slow down'}}), id='http-429'),
    pytest.param(lambda _task: httpx.Response(200, text='<html>proxy</html>'), id='unreadable-ack'),
    pytest.param(_http(400, lambda task: {'data': [_item(task)]}), id='rejection-with-acceptance-data'),
])
def test_680_ambiguous_submit_never_reposts_and_queries_the_same_task(nb3_680, post_reply):
    h = nb3_680
    h.post_reply = post_reply
    task = _nb3_run(h)

    assert h.calls == _wire(h, gets=2, archived=True)
    h.assert_archived(task)


@pytest.mark.parametrize('responses', [
    pytest.param([_http(status, {'error': 'maybe accepted'}) for status in (408, 409, 425, 429, 500, 503)],
                 id='ambiguous-status'),
    pytest.param([_http(400, {'data': [_item('task')]}), _http(404, {'accepted': True}),
                  _http(413, {'error': {'requestId': 'task'}})], id='acceptance-evidence'),
])
def test_684_ambiguous_http_submit_is_not_rejection(responses):
    for reply in responses:
        response = reply('task')
        assert soon_runware._nb3_submit_rejection(response, ()) is None, response.status_code


@pytest.mark.parametrize('error', [httpx.WriteError, httpx.RemoteProtocolError],
                         ids=['connection-reset', 'disconnected'])
def test_684_submit_transport_failure_polls_without_replay(monkeypatch, error):
    attempts = []
    journal = []
    queries = []

    def fail_after_send(request):
        attempts.append(json.loads(request.content)[0]['taskUUID'])
        raise error('synthetic transport failure')

    async def checkpoint(task_uuid, *_args, **_kwargs):
        journal.append(task_uuid)

        async def retract():
            pytest.fail('a possibly accepted receipt must not be withdrawn')

        return retract

    async def poll(_client, task_uuid, _headers, **_kwargs):
        queries.append(task_uuid)
        return {'images': [{'url': _RESULT_URL}], 'request_id': task_uuid}

    monkeypatch.setattr(main, 'provider_env_key_value', lambda _: _KEY)
    monkeypatch.setattr(soon_runware, '_nb3_client', lambda *_: httpx.AsyncClient(
        transport=httpx.MockTransport(fail_after_send), trust_env=False))
    monkeypatch.setattr(soon_runware, 'runware_nb3_poll', poll)
    token = generation.IMAGE_POLL_RECEIPT.set(checkpoint)
    try:
        _, result = asyncio.run(soon_runware.runware_nb3_generate(
            _PROMPT, '1024x1024', _NB3, [], _official(), {}, None))
    finally:
        generation.IMAGE_POLL_RECEIPT.reset(token)

    assert attempts == queries == journal == [result['request_id']]


@pytest.mark.parametrize(('reply', 'fields'), [
    pytest.param(_ACK, '2xx status=200 codes=-', id='accepted'),
    pytest.param(_http(200, lambda t: {'errors': _errors(t)}), '2xx status=200 codes=contentModeration',
                 id='errors-in-2xx'),
    pytest.param(_http(400, lambda t: {'errors': [{'code': 'invalidPositivePromptLength', 'taskUUID': t,
                                                   'message': f'{_PROMPT} Bearer {_KEY}'}]}),
                 '4xx status=400 codes=invalidPositivePromptLength', id='rejected-4xx'),
    pytest.param(_http(503, {'error': {'code': f'upstream_{_KEY}', 'message': _PROMPT}}),
                 '5xx status=503 codes=upstream_[redacted]', id='ambiguous-5xx'),
    pytest.param(_raise(httpx.ReadTimeout), 'timeout status=ReadTimeout codes=-', id='timeout'),
    pytest.param(_raise(httpx.RemoteProtocolError), 'transport status=RemoteProtocolError codes=-',
                 id='disconnected'),
])
def test_681_submit_response_is_logged_without_body_or_prompt(monkeypatch, caplog, reply, fields):
    # #681 冒烟 A：没有提交响应的记录，事后分不清「上游没建任务」和「建了但查不到」。
    sent = []

    def answer(request):
        sent.append(json.loads(request.content)[0]['taskUUID'])
        return reply(sent[0])

    async def checkpoint(*_args, **_kwargs):
        async def retract():
            pass
        return retract

    async def poll(_client, task_uuid, _headers, **_kwargs):
        return {'images': [{'url': _RESULT_URL}], 'request_id': task_uuid}

    monkeypatch.setattr(main, 'provider_env_key_value', lambda _: _KEY)
    monkeypatch.setattr(soon_runware, '_nb3_client', lambda *_: httpx.AsyncClient(
        transport=httpx.MockTransport(answer), trust_env=False))
    monkeypatch.setattr(soon_runware, 'runware_nb3_poll', poll)
    token = generation.IMAGE_POLL_RECEIPT.set(checkpoint)
    caplog.set_level('INFO', logger=generation.logger.name)
    try:
        asyncio.run(soon_runware.runware_nb3_generate(_PROMPT, '1024x1024', _NB3, [], _official(), {}, None))
    except HTTPException:
        pass
    finally:
        generation.IMAGE_POLL_RECEIPT.reset(token)

    line, = [record.getMessage() for record in caplog.records if 'Runware NB3 submit' in record.getMessage()]
    assert line.endswith(f'task={sent[0][:8]} {fields}'), line
    assert sent[0] not in line and _PROMPT not in line and _KEY not in line and 'blocked' not in line


def test_680_unresolved_submit_stays_recoverable_and_manual_recovery_never_reposts(nb3_680):
    h = nb3_680
    h.post_reply = _raise(httpx.ReadTimeout)
    h.replies = [_MISSING]
    task = _nb3_run(h)

    assert task['status'] == 'failed' and task['submission_unknown'] and task['can_recover'], task
    assert h.calls == _wire(h, gets=6, archived=False)

    h.replies = [_SUCCESS]
    response = h.client.get(f'/api/project-library/{h.pid}/image-generation-tasks/{h.task_id}', params={'recover': 1})
    assert response.status_code == 200, response.text
    h.assert_archived(response.json())
    assert h.calls == _wire(h, gets=7, archived=True)


@pytest.mark.parametrize(('post_reply', 'expected'), [
    pytest.param(_http(400, lambda task: {'errors': [{'code': 'invalidParameter', 'parameter': 'width',
                                                      'message': f'bad width Bearer {_KEY}', 'taskUUID': task}]}),
                 'width: bad width', id='runware-errors-400'),
    pytest.param(_SIZE_REJECTION, '参考图总量过大（HTTP 413）：gateway body too large', id='gateway-size-413'),
    pytest.param(_raise(httpx.ConnectError), '请求没有发出，未扣费', id='never-sent'),
])
def test_680_explicit_rejection_retracts_the_task_uuid_as_unsent_and_unbilled(nb3_680, post_reply, expected):
    h = nb3_680
    h.post_reply = post_reply
    task = _nb3_run(h)

    assert h.calls == _wire(h, gets=0, archived=False)
    assert task['status'] == 'failed', task
    assert not task.get('submission_unknown') and not task.get('can_recover') and not task.get('upstream_task_id')
    assert any(slot.get('task_id') == h.task_uuid for receipt in h.receipts for slot in receipt['slots'].values())
    assert not any(slot.get('task_id') for slot in h.receipts[-1]['slots'].values())
    history = _history(h)
    assert history['status'] == 'failed' and history['outputs'] == []
    assert not history.get('submission_unknown') and not history.get('upstream_task_id')
    assert not history.get('bound_image_poll')
    for row in (task, history):
        assert expected in row['error'], row
        assert '可能已扣费' not in row['error'], row
    if post_reply is _SIZE_REJECTION:
        assert history['failure']['code'] == 'UPSTREAM_REJECTED'
        assert '比例' not in history['failure']['hint'] and '尺寸' not in history['failure']['hint']
    assert _KEY not in json.dumps([task, history])


@pytest.mark.parametrize(('code', 'responses'), [
    pytest.param('INVALID_API_KEY', [
        (_http(401, {'error': {'code': 'invalid_api_key', 'message': f'bad key {_KEY}'}}), 'bad key'),
        (_http(403, {'error': 'channel disabled'}), 'channel disabled'),
    ], id='authentication'),
    pytest.param('QUOTA_EXHAUSTED', [
        (_http(402, {'error': {'code': 'insufficient_balance', 'message': 'top up'}}), 'top up'),
        (_http(403, {'errors': [{'code': 'insufficientBalance', 'message': 'top up'}]}), 'top up'),
    ], id='balance'),
    pytest.param('UPSTREAM_REJECTED', [
        (lambda _: httpx.Response(404, text='<html>404</html>'), '服务商拒绝了提交。'),
        (_SIZE_REJECTION, 'gateway body too large'),
    ], id='non-parameter'),
    pytest.param('INVALID_PARAMS', [(_http(422, {'error': 'bad input'}), 'bad input')], id='validation'),
])
def test_684_gateway_rejection_classifies_by_status(code, responses):
    for reply, reason in responses:
        response = reply('task')
        status = response.status_code
        rejected = soon_runware._nb3_submit_rejection(response, (_KEY,))

        assert rejected.upstream_status == status and rejected.submission_unknown is False
        failure = describe_failure(rejected, _PROVIDER, agent_batch=True)
        public = failure['failure']
        assert public['code'] == code
        title = '参考图总量过大' if status == 413 else '服务商拒绝了请求'
        assert f'{title}（HTTP {status}）：{reason}' in public['message']
        if status in (404, 413):
            assert '比例' not in public['hint'] and '尺寸' not in public['hint']
        assert failure['pause_batch'] is (code in ('INVALID_API_KEY', 'QUOTA_EXHAUSTED'))
        assert failure['replay_safe'] is failure['automatic_retry'] is False
        assert _KEY not in json.dumps(failure)


def test_680_receipt_that_cannot_be_persisted_blocks_the_paid_post(nb3_680):
    h = nb3_680
    attach = h.store.attach_media_generation_provider_task

    def refuse_task_uuid(project_id, task_id, receipt):
        if any(slot.get('soon_runware') for slot in receipt['slots'].values()):
            raise OSError('synthetic receipt persistence failure')
        return attach(project_id, task_id, receipt)

    h.monkeypatch.setattr(h.store, 'attach_media_generation_provider_task', refuse_task_uuid)
    task = _nb3_run(h)

    assert h.calls == []
    assert task['status'] == 'failed' and not task.get('submission_unknown') and not task.get('can_recover'), task
    assert '未发出' in task['error'] and '不会扣费' in task['error'], task['error']


@pytest.mark.parametrize(('post_reply', 'reply', 'gets'), [
    pytest.param(_ACK, _http(400, lambda t: {'errors': _errors(t)}), 1, id='query-names-this-task'),
    pytest.param(_http(200, lambda t: {'errors': _errors(t)}), _SUCCESS, 0, id='error-in-ack'),
])
def test_680_provider_confirmed_failure_is_terminal_and_safe(nb3_680, post_reply, reply, gets):
    h = nb3_680
    h.post_reply, h.replies = post_reply, [reply]
    task = _nb3_run(h)

    assert h.calls == _wire(h, gets=gets, archived=False)
    assert task['status'] == 'failed' and not task.get('submission_unknown') and not task.get('can_recover'), task
    history = _history(h)
    assert history['provider_confirmed_failure'] is True
    assert 'Content was blocked' in history['error']
    assert _KEY not in json.dumps([task, history])


def test_680_runware_native_result_is_archived(nb3_680):
    h = nb3_680
    h.replies = [_http(200, {'status': 'unknown'}), _http(200, lambda t: {'data': [_item(t, imageURL=_RESULT_URL)]})]
    task = _nb3_run(h)

    assert h.calls == _wire(h, gets=2, archived=True)
    h.assert_archived(task)


@pytest.mark.parametrize(('expected', 'bodies'), [
    pytest.param('failed', [
        {'status': 'error', 'data': [], 'errors': _errors('t')},
        {'status': 'partial', 'errors': _errors('t')},
    ], id='without-image'),
    pytest.param('completed', [
        {'status': 'partial', 'data': [_item('t', imageURL=_RESULT_URL)], 'errors': _errors('t')},
        {'data': {'status': 'success', 'data': [_item('t', imageURL=_RESULT_URL)]}},
    ], id='with-image'),
])
def test_684_classify_result_envelopes(expected, bodies):
    for body in bodies:
        outcome, result = soon_runware._nb3_classify(body, 't', sensitive=(_KEY,))

        assert outcome == expected, body
        if expected == 'failed':
            assert 'Content was blocked' in result and _KEY not in result
        else:
            assert result['request_id'] == 't' and extract_images(result) == [{'type': 'url', 'value': _RESULT_URL}]


@pytest.mark.parametrize('field', ['imageDataURI', 'imageBase64Data'])
def test_680_inline_image_results_are_readable(field):
    encoded = base64.b64encode(_png_590('red')).decode('ascii')
    value = f'data:image/png;base64,{encoded}' if field == 'imageDataURI' else encoded
    outcome, result = soon_runware._nb3_classify({'status': 'success', 'data': [_item('t', **{field: value})]}, 't')

    assert outcome == 'completed'
    image, = extract_images(result)
    assert encoded in json.dumps(image)


@pytest.mark.parametrize(('reply', 'gets'), [
    pytest.param(_http(401, {'error': 'expired key'}), 1, id='query-denied'),
    pytest.param(_http(200, {'status': 'success', 'data': []}), 2, id='success-without-image'),
])
def test_680_unprovable_query_result_is_unknown_not_failed(nb3_680, reply, gets):
    h = nb3_680
    h.replies = [reply]
    task = _nb3_run(h)

    assert h.calls == _wire(h, gets=gets, archived=False)
    assert task['status'] == 'failed' and task['submission_unknown'] and task['can_recover'], task


def test_680_restart_resumes_the_original_task_uuid_without_post(nb3_680):
    h = nb3_680

    def interrupted(_task_uuid):
        raise asyncio.CancelledError

    h.replies = [interrupted, _SUCCESS]
    assert _nb3_submit(h).status_code == 202
    h.forget_browser_worker()
    assert h.calls == _wire(h, gets=1, archived=False)

    h.store.close()
    h.store = ProjectStore(h.store.root, snapshot_delay=0)
    h.monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', h.store)
    h.read_browser_task(recover=True)
    h.assert_archived(h.wait_browser())
    assert h.calls == _wire(h, gets=2, archived=True)


def _nb3_references(h, count):
    specs = []
    for index in range(count):
        color = (24 + 64 * (index % 4), 30 + 64 * (index // 4 % 4), 40)
        record = h.store.import_media(h.pid, _png_590(color), f'ref-680-{index}.png', 'image/png')
        specs.append((record['asset_id'], color))
    return specs[::-1]


def test_680_reference_images_travel_as_ordered_data_uris(nb3_680):
    h = nb3_680
    refs = _nb3_references(h, 13)
    alpha_ref = io.BytesIO()
    pnginfo = PngImagePlugin.PngInfo()
    pnginfo.add_text('synthetic-padding', 'offline' * 8000)
    with Image.new('RGBA', (895, 1120), (120, 130, 140, 137)) as original:
        original.save(alpha_ref, 'PNG', pnginfo=pnginfo)
    alpha_bytes = alpha_ref.getvalue()
    asset = h.store.import_media(h.pid, alpha_bytes, 'alpha-684.png', 'image/png')['asset_id']
    refs.insert(1, (asset, (120, 130, 140)))
    task = _nb3_run(h, refs=[asset for asset, _ in refs], size='', ratio='3:2', resolution='2k', output_format='jpeg')

    body = _body(h)
    assert (body['width'], body['height'], body['outputFormat']) == (2496, 1664, 'JPG')
    assert set(body['inputs']) == {'referenceImages'}
    for value, (asset_id, color) in zip(body['inputs']['referenceImages'], refs, strict=True):
        header, encoded = value.split(';base64,', 1)
        assert header == 'data:image/webp'
        payload = base64.b64decode(encoded, validate=True)
        with Image.open(io.BytesIO(payload)) as decoded:
            assert decoded.format == 'WEBP'
            with decoded.convert('RGBA') as rgba:
                r, g, b, alpha = rgba.getpixel((0, 0))
            assert max(abs(a - b) for a, b in zip((r, g, b), color, strict=True)) <= 4
            if asset_id == asset:
                assert decoded.size == (895, 1120) and alpha == 137
                assert len(payload) < len(alpha_bytes)
    with h.reopen() as reader:
        path = reader.media_record(h.pid, asset)['path']
        assert Path(path).read_bytes() == alpha_bytes
    assert 'settings' not in body
    h.assert_archived(task)


@pytest.mark.parametrize('over_budget', [False, True], ids=['exact', 'one-byte-over'])
def test_684_reference_json_budget_is_measured_before_the_paid_post(nb3_680, over_budget):
    h = nb3_680
    prompt = '画出「火花」和一个 "引用"\n换行'
    second = _png_590('red')
    refs = [h.reference['asset_id'], h.store.import_media(h.pid, second, 'second-684.png', 'image/png')['asset_id']]
    reference_urls = [soon_runware._nb3_reference_data_url(f'data:image/png;base64,{base64.b64encode(raw).decode("ascii")}')
                      for raw in (h.reference_bytes, second)]
    body = [{
        'taskType': 'imageInference', 'taskUUID': str(uuid.UUID(int=0)), 'model': 'google:gemini-nano-banana@3',
        'positivePrompt': prompt, 'width': 1024, 'height': 1024, 'outputFormat': 'PNG',
        'includeCost': True, 'deliveryMethod': 'async', 'inputs': {'referenceImages': reference_urls},
    }]
    encoded = httpx.Request('POST', _SUBMIT, json=body).content
    assert len(encoded) > len(encoded.decode('utf-8'))
    h.monkeypatch.setattr(soon_runware, 'SOON_BODY_LOCAL_BYTES', len(encoded) - over_budget)

    task = _nb3_run(h, refs=refs, prompt=prompt)

    if not over_budget:
        post, = h.posts
        assert post.content == encoded.replace(str(uuid.UUID(int=0)).encode(), h.task_uuid.encode(), 1)
        h.assert_archived(task)
        return
    assert not h.calls and not h.posts, 'local refusal must precede all provider traffic'
    assert not any(slot.get('task_id') for receipt in h.receipts for slot in receipt['slots'].values())
    for row in (task, _history(h)):
        assert row['status'] == 'failed' and not row.get('submission_unknown'), row
        assert not row.get('upstream_task_id') and not row.get('can_recover') and not row.get('bound_image_poll'), row
        assert '未发出' in row['error'] and '不会扣费' in row['error'] and '可能已扣费' not in row['error']
        assert '减少参考图' in row['error'] and '更小' in row['error']


def test_680_fifteenth_reference_is_refused_before_the_wire(nb3_680):
    h = nb3_680
    response = _nb3_submit(h, refs=[asset for asset, _ in _nb3_references(h, 15)])

    assert response.status_code == 400, response.text
    assert 'reference_count' in response.json()['detail']['incompatible_parameters']
    assert h.calls == []


def test_680_table_sizes_survive_the_project_route_unchanged(nb3_680):
    h = nb3_680
    task = _nb3_run(h, size='11264x1408', ratio='8:1', resolution='4k')

    assert (_body(h)['width'], _body(h)['height']) == (11264, 1408)
    h.assert_archived(task)


def test_680_invalid_geometry_never_reaches_the_wire(nb3_680):
    h = nb3_680
    response = _nb3_submit(h, size='4096x4096', ratio='1:1', resolution='1k')
    if response.status_code == 202:
        assert h.wait_browser()['status'] == 'failed'
    else:
        assert response.status_code == 400, response.text
    assert h.calls == []


@pytest.mark.parametrize('cases', [
    pytest.param([('1536x1024', '3:2', '1k'), ('1344x756', '1:1', '1k')], id='explicit-size'),
    pytest.param([('', '9:21', '1k'), ('', '1:1', '8k')], id='unsupported-selection'),
])
def test_684_wire_fields_reject_invalid_geometry(cases):
    for size, ratio, resolution in cases:
        with pytest.raises(HTTPException) as refused:
            soon_runware.runware_nb3_wire_fields(size, {'aspect_ratio': ratio, 'resolution': resolution})
        assert refused.value.status_code == 400


def test_680_builtin_size_table_covers_every_offered_combination():
    spec = load_specs()['image_models'][_NB3]
    table, limits = spec['size_table'], spec['limits']

    assert tuple(spec['parameters']['aspect_ratio']['options']) == _RATIOS
    assert spec['parameters']['resolution']['options'] == ['1K', '2K', '4K']
    assert set(table) == {'1k', '2k', '4k'}
    for tier, row in table.items():
        assert set(row) == set(_RATIOS)
        for ratio, size in row.items():
            width, height = map(int, size.split('x'))
            assert limits['min_pixels'] <= width * height <= limits['max_pixels']
            assert max(width, height) <= limits['max_ratio'] * min(width, height)
            assert soon_runware.runware_nb3_wire_fields('', {'aspect_ratio': ratio, 'resolution': tier}) == {
                'size': size, 'aspect_ratio': ratio, 'resolution': tier, 'output_format': 'png'}
    assert table['1k']['4:5'] == '895x1120'
    assert table['2k']['21:9'] == '3061x1312'
    for ratio in _RATIOS:
        assert [int(v) for v in table['4k'][ratio].split('x')] == [2 * int(v) for v in table['2k'][ratio].split('x')]


def _official(**changes):
    return {'id': 'soon-680', 'name': 'soon', 'base_url': _ORIGIN, 'protocol': 'openai',
            'image_request_mode': 'openai', 'image_models': [_NB3], **changes}


def test_680_routing_never_hands_the_model_a_size_outside_its_table():
    provider = normalize_provider(_official(image_models=[_NB3, 'gpt-image-2']))
    request = ImageGenerationRequest(_PROMPT, '1536x1024', 1536, 1024, '3:2', '1k')

    with pytest.raises(ModelRoutingError) as refused:
        route_configured_image_generation(request, [provider], provider_id='soon-680', model=_NB3)
    assert refused.value.incompatible_parameters == ['size']
    assert route_configured_image_generation(request, [provider]).model == 'gpt-image-2'


@pytest.mark.parametrize('changes', [
    pytest.param({}, id='origin'),
    pytest.param({'base_url': f'{_ORIGIN}/v1/'}, id='v1'),
])
def test_680_adding_the_model_id_on_official_soon_is_enough(changes):
    provider = normalize_provider(_official(**changes))
    capability = provider['image_model_capabilities'][_NB3]

    assert soon_runware.runware_nb3_matches(provider, _NB3)
    assert capability['spec_model'] == _NB3
    assert tuple(capability['aspect_ratios']) == _RATIOS
    assert capability['resolutions'] == ['1k', '2k', '4k']
    assert capability['max_reference_images'] == 14
    assert capability['custom_size'] is False and capability['arbitrary_size'] is False
    assert capability['size_table'] == load_specs()['image_models'][_NB3]['size_table']
    # Saving the settings page feeds the normalized value back in.
    assert normalize_provider(provider)['image_model_capabilities'][_NB3] == capability


@pytest.mark.parametrize(('changes', 'model'), [
    pytest.param({'base_url': 'https://api.soonstudio.ai.lookalike.invalid'}, _NB3, id='lookalike-host'),
    pytest.param({'base_url': 'http://api.soonstudio.ai'}, _NB3, id='plain-http'),
    pytest.param({'base_url': f'{_ORIGIN}/proxy'}, _NB3, id='other-path'),
    pytest.param({'image_generation_endpoint': 'https://custom.invalid/generate'}, _NB3, id='custom-generation'),
    pytest.param({'image_edit_endpoint': 'https://custom.invalid/edit'}, _NB3, id='custom-edit'),
    pytest.param({'protocol': 'apimart'}, _NB3, id='other-protocol'),
    pytest.param({}, 'runware/google-gemini-nano-banana-2', id='other-runware-model'),
    pytest.param({}, 'openrouter/google/gemini-nano-banana-3', id='openrouter-nano-banana-3'),
])
def test_680_only_the_exact_official_route_matches(changes, model):
    provider = normalize_provider(_official(image_models=[model], **changes))

    assert not soon_runware.runware_nb3_matches(provider, model)
    capability = provider['image_model_capabilities'][model]
    assert capability.get('spec_model') != _NB3 and 'size_table' not in capability


def test_680_other_routes_keep_openai_multipart(nb3_680):
    h = nb3_680
    h.provider.update(base_url=f'{_ORIGIN}/v1', image_models=[_MODEL])
    h.provider['image_model_capabilities'] = normalize_image_model_capabilities({}, [_MODEL], h.provider)
    response = _nb3_submit(h, refs=[h.reference['asset_id']])
    assert response.status_code == 202, response.text
    h.wait_browser()

    post, = h.posts
    assert post.url.path == '/v1/images/edits'
    assert post.headers['content-type'].startswith('multipart/form-data')
    assert not any(url.path.startswith('/runware/') for _, url in h.calls)


def test_680_agent_catalog_and_node_settings_use_the_fixed_table(nb3_680):
    h = nb3_680
    row, = [item for item in list_agent_image_models() if item['model'] == _NB3]
    assert row['aspect_ratios'] == list(_RATIOS)
    assert row['resolutions'] == ['1k', '2k', '4k']
    assert row['output_formats'] == ['png', 'jpeg', 'webp']

    node = {'type': 'smart-image', 'runSettings': {
        'provider_id': _PROVIDER, 'model': _NB3, 'ratio': 'portrait45', 'resolution': '2k'}}
    settings = agent_image_settings.image_settings(node, {}, [h.provider], lambda _model: None)
    assert (settings['size'], settings['aspect_ratio'], settings['resolution']) == ('1817x2272', '4:5', '2k')
    assert agent_image_wire_fields(h.provider, _NB3, settings['size'], 'auto', {
        'aspect_ratio': '4:5', 'resolution': '2k'}, has_images=False, has_masks=False)['size'] == '1817x2272'
    # The ratio-retry path must read the same table and never fall back to generic pixels.
    capability = h.provider['image_model_capabilities'][_NB3]
    assert agent_image_settings.model_size_for_ratio(capability, '5:4', '', '4k', {}) == '4544x3634'
    assert agent_image_settings.model_size_for_ratio(capability, '9:21', '', '1k', {}) == ''


def test_680_agent_generation_persists_owner_before_post(nb3_680):
    h = nb3_680
    _set_agent_nb3(h, ratio='portrait45', resolution='2k')
    task = h.run('agent')

    body = _body(h)
    assert _PROMPT in body['positivePrompt']
    assert (body['width'], body['height']) == (1817, 2272)
    reference, = body['inputs']['referenceImages']
    assert reference.startswith('data:image/webp;base64,')
    (_, pending), = h.pending_at_post
    receipt = pending['provider_task']
    assert receipt['slots']['0']['task_id'] == h.task_uuid and receipt['slots']['0']['soon_runware']
    assert receipt['agent_owner']['source_node_id'] == 'result' and receipt['agent_owner']['op_id']
    assert h.calls == _wire(h, gets=2, archived=True)
    h.assert_archived(task)
    row, = h.batch['items']
    assert row['attempts'] == h.batch['approved_count'] == h.batch['spent'] == 1


@pytest.mark.parametrize(('post_reply', 'reply', 'gets'), [
    pytest.param(_raise(httpx.ReadTimeout), _MISSING, 6, id='unknown'),
    pytest.param(_ROUTE_REJECTION, _SUCCESS, 0, id='gateway-route-404'),
    pytest.param(_ACK, _http(200, {'status': 'error'}), 1, id='failed'),
])
def test_680_agent_failures_are_never_replayed_despite_retry_budget(nb3_680, post_reply, reply, gets):
    h = nb3_680
    _set_agent_nb3(h)
    h.post_reply, h.replies = post_reply, [reply]
    task = h.run('agent')

    assert h.calls == _wire(h, gets=gets, archived=False)
    assert task['status'] == 'failed', task
    row, = h.batch['items']
    assert row['attempts'] == 1
    history = _history(h)
    assert history['replay_safe'] is False
    if post_reply is _ROUTE_REJECTION:
        for failure in (row['failure'], task['failure'], history['failure']):
            assert failure['code'] == 'UPSTREAM_REJECTED'
            assert '服务商拒绝了请求（HTTP 404）：route not found' in failure['message']
        assert not task.get('submission_unknown') and not task.get('can_recover')
        assert _KEY not in json.dumps([row, task, history])


def test_680_expired_result_link_does_not_query_the_generic_task_endpoint(nb3_680):
    h = nb3_680
    h.monkeypatch.setattr(api_project_library, 'recover_project_image_task', lambda *_args, **_kwargs: ({}, {}))
    queue = {'project_id': h.pid, 'task_id': 'task-680', 'provider_id': _PROVIDER, 'model': _NB3,
             'provider_identity': api_project_library.provider_identity(
                 h.provider, main.api_headers(provider=h.provider))}

    with pytest.raises(api_project_library.ResultLinkExpired):
        asyncio.run(api_project_library._recover_project_image_result_link(
            queue, {'upstream_task_id': str(uuid.uuid4())}))
    assert h.calls == []
