"""#585: exercise Soon H3 gateway rejections through the paid routes, offline."""
import json

import httpx
import pytest

from app.services import generation, image_transport
from tests.test_agent_batch_400 import status_until
from tests.test_agent_generation_failures_401 import start_batch
from tests.test_soon_async_edits_590 import soon_edits_590  # noqa: F401
from tests.test_soon_h3_fal_585 import (  # noqa: F401
    _KEY, _ORIGIN, _PROMPT, _QUEUE, _REQUEST_ID, _RESULT, _STATUS,
    _assert_h3_post, _set_agent_h3, _submit_browser, h3_fal_585,
)
from tests.test_soon_h3_fal_submit_boundary_585 import (  # noqa: F401
    _read_h3_submit_journal_585, h3_submit_boundary_585,
)


_CREATE_H3_GATEWAY_CLIENT_585 = image_transport.create_image_transport_client


@pytest.fixture
def h3_gateway_585(h3_submit_boundary_585, monkeypatch):
    h, checkpoints = h3_submit_boundary_585

    def install(route, reply, *, polls=None):
        post = ('POST', httpx.URL(f'{_QUEUE}/{route}'))
        polls = polls or {}

        def receive(request):
            call = (request.method, request.url)
            h.calls.append(call)
            assert request.headers['authorization'] == f'Bearer {_KEY}'
            if call == post:
                h.posts.append(request)
                return reply(request)
            assert request.method == 'GET' and request.url in polls, f'unexpected outbound call: {call}'
            return polls[request.url]

        def offline_client(provider=None, **options):
            assert options['target_url'] == _ORIGIN and options['direct'] is False
            assert options['max_upload_retries'] == 0
            return _CREATE_H3_GATEWAY_CLIENT_585(
                provider, **options, transport=httpx.MockTransport(receive), trust_env=False,
            )

        monkeypatch.setattr(generation, '_create_image_transport_client', offline_client)
        return post

    return h, checkpoints, install


def _run_h3_gateway_browser_585(h, route, *, recover=True):
    response = _submit_browser(h, refs=[h.reference['asset_id']] if route == 'edit' else [])
    assert response.status_code == 202, response.text
    task = h.wait_browser()
    h.forget_browser_worker()
    return task, h.read_browser_task(recover=recover)


def _assert_h3_gateway_failure_585(h, checkpoints, task, recovered, message, code):
    history = _read_h3_submit_journal_585(h, checkpoints, task, recovered)
    for row in (history, task, recovered, task['result']['history_record'], recovered['result']['history_record']):
        assert '可能已扣费' not in row['error'], row
        assert row.get('submission_unknown', False) is False
        assert message in row['error']
    for row in (history, task['result']['history_record'], recovered['result']['history_record']):
        assert row['failure']['code'] == code
        assert not row.get('automatic_retry')
    return history


@pytest.mark.parametrize('route', ['text-to-image', 'edit'])
@pytest.mark.parametrize('status,error,message,code', [
    (401, 'unauthorized', 'unauthorized', 'INVALID_API_KEY'),
    (402, 'payment_required', 'payment required', 'QUOTA_EXHAUSTED'),
    (403, 'forbidden', 'access forbidden', 'INVALID_API_KEY'),
    (400, 'bad_request', 'invalid image parameters', 'INVALID_PARAMS'),
], ids=['401', '402', '403', '400'])
def test_585_h3_browser_gateway_rejection(h3_gateway_585, route, status, error, message, code):
    h, checkpoints, install = h3_gateway_585
    post = install(route, lambda _: httpx.Response(status, json={'error': error, 'message': message}))
    task, recovered = _run_h3_gateway_browser_585(h, route)

    assert h.calls == [post]
    body = _assert_h3_post(h, route)
    assert bool(body.get('image_urls')) is (route == 'edit')
    _assert_h3_gateway_failure_585(h, checkpoints, task, recovered, message, code)


@pytest.mark.parametrize('status,body,message,code', [
    pytest.param(400, {'error': 'rejected by gateway'}, 'rejected by gateway', 'INVALID_PARAMS', id='error-only'),
    pytest.param(403, {'message': 'insufficient balance'}, 'insufficient balance', 'QUOTA_EXHAUSTED', id='quota-text'),
    pytest.param(404, None, '404', 'INVALID_PARAMS', id='non-json'),
])
def test_585_h3_gateway_submission_message_fallback(h3_gateway_585, status, body, message, code):
    h, checkpoints, install = h3_gateway_585
    reply = httpx.Response(status, text='private gateway page') if body is None else httpx.Response(status, json=body)
    post = install('text-to-image', lambda _: reply)
    task, recovered = _run_h3_gateway_browser_585(h, 'text-to-image')

    assert h.calls == [post]
    history = _assert_h3_gateway_failure_585(h, checkpoints, task, recovered, message, code)
    assert 'private gateway page' not in history['error']


@pytest.mark.parametrize('structured', [False, True], ids=['gateway-message', 'fal-detail'])
def test_585_h3_gateway_submission_redacts_echo_without_losing_detail(h3_gateway_585, structured):
    h, checkpoints, install = h3_gateway_585
    safe = 'shape mismatch'
    ignored = 'less specific message'
    link = 'https://example.invalid/private-signed-url?secret=echo'
    echoed = []

    def reply(request):
        image, = json.loads(request.content)['image_urls']
        echoed.extend((_KEY, link, image))
        message = f'{safe}; {_PROMPT}; {_KEY}; {link}; {image}'
        body = {'message': message}
        if structured:
            body = {'message': ignored, 'detail': [{'loc': ['body', 'image_size'], 'msg': message, 'input': image}]}
        return httpx.Response(422, json=body)

    post = install('edit', reply)
    task, recovered = _run_h3_gateway_browser_585(h, 'edit')

    assert h.calls == [post]
    history = _assert_h3_gateway_failure_585(h, checkpoints, task, recovered, safe, 'INVALID_PARAMS')
    assert ('image_size' in history['error']) is structured
    diagnostic = json.dumps([row.get('details') for row in (task, recovered, history)])
    assert all(secret not in json.dumps((task, recovered, history)) for secret in echoed)
    assert all(text not in history['error'] and text not in diagnostic for text in (_PROMPT, ignored, 'data:image/'))


@pytest.mark.parametrize('status,evidence', [
    pytest.param(408, {}, id='408'),
    pytest.param(425, {}, id='425'),
    pytest.param(429, {}, id='429'),
    pytest.param(400, {'request_id': 'offline-unvalidated-request-585'}, id='request-id'),
    pytest.param(402, {'data': {'status': 'accepted'}}, id='nested-acceptance'),
])
def test_585_h3_gateway_submit_does_not_claim_ambiguous_responses_unpaid(h3_gateway_585, status, evidence):
    h, checkpoints, install = h3_gateway_585
    post = install('text-to-image', lambda _: httpx.Response(status, json={
        'message': 'rejected by gateway', 'detail': 'contradictory validation detail', **evidence,
    }))
    task, recovered = _run_h3_gateway_browser_585(h, 'text-to-image')

    assert h.calls == [post]
    history = _read_h3_submit_journal_585(h, checkpoints, task, recovered)
    for row in (history, task, recovered):
        assert row['submission_unknown'] is True
        assert '可能已扣费' in row['error']
    assert not history.get('automatic_retry')


@pytest.mark.parametrize('failed_poll', [_STATUS, _RESULT], ids=['status', 'result'])
def test_585_h3_gateway_poll_rejection_keeps_accepted_receipt(h3_gateway_585, failed_poll):
    h, checkpoints, install = h3_gateway_585
    rejected = httpx.Response(400, json={'message': 'upstream gateway rejected the poll'})
    polls = {_STATUS: rejected} if failed_poll == _STATUS else {
        _STATUS: httpx.Response(200, json={'status': 'COMPLETED', 'request_id': _REQUEST_ID}),
        _RESULT: rejected,
    }
    post = install('edit', lambda _: httpx.Response(200, json=h.fal_reply), polls=polls)
    task, recovered = _run_h3_gateway_browser_585(h, 'edit', recover=False)

    assert h.calls == [post, *(('GET', url) for url in polls)]
    assert any(slot.get('task_id') == _REQUEST_ID for _, receipt in checkpoints for slot in receipt['slots'].values())
    with h.reopen() as reader:
        history = h.history_entry(reader)
    for row in (task, recovered, history):
        assert row['status'] == 'failed' and row['submission_unknown'] is True
        assert row['upstream_task_id'] == _REQUEST_ID
        assert '可能已扣费' in row['error']
    assert task['can_recover'] and recovered['can_recover']


def test_585_h3_agent_gateway_402_pauses_remaining_batch(h3_gateway_585):
    h, checkpoints, install = h3_gateway_585
    _set_agent_h3(h)
    settings = h.store.find_canvas_node(h.pid, 'result')['runSettings']
    h.store.apply_mutations(h.pid, [{'op': 'upsert_node', 'node': {
        'id': 'next-585', 'type': 'smart-image', 'prompt': 'Second synthetic image', 'runSettings': settings,
    }}], base_revision=h.store.canvas(h.pid)['revision'])
    post = install('edit', lambda _: httpx.Response(402, json={'error': 'no_funds', 'message': 'payment required'}))
    batch_id = start_batch(h, ('result', 'next-585'), max_retries=3)
    batch = status_until(h, batch_id, lambda data: data['status'] in {'done', 'paused'}, timeout=12)

    assert batch['status'] == 'paused' and batch['reason'] == 'QUOTA_EXHAUSTED', batch
    first, remaining = batch['items']
    assert first['node_id'] == 'result' and first['status'] == 'paused' and first['attempts'] == 1
    assert remaining['node_id'] == 'next-585' and remaining['status'] == 'queued' and remaining['attempts'] == 0
    assert remaining['task_id'] is None
    assert h.calls == [post]
    _assert_h3_post(h, 'edit')
    h.task_id = first['task_id']
    response = h.client.get(f'/api/projects/{h.pid}/generate/tasks/{h.task_id}', headers={'X-Agent-Project': h.pid})
    assert response.status_code == 200, response.text
    task = response.json()
    history = _read_h3_submit_journal_585(h, checkpoints, task)
    for row in (first, task, history):
        assert row['failure']['code'] == 'QUOTA_EXHAUSTED'
    assert history.get('submission_unknown', False) is False
    assert '可能已扣费' not in history['error']
    assert not history.get('automatic_retry')
