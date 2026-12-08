"""#560 D: paid Agent batch settlement via the real ASGI, journal and image adapter."""
import base64
import io
import json
import socket
from queue import Queue
from types import SimpleNamespace

from fastapi.testclient import TestClient
import httpx
from PIL import Image
import pytest

import main
from app import core
from app.project_sessions import register_project_session, unregister_project_session
from app.services import generation, image_transport, secret_store
from app.services.agent_host import AgentSession, agent_host_manager
from firefly_projects import ProjectStore
from tests.agent_batch_wait import wait_for_batch
from tests.test_agent_batch_400 import confirm, rest, status_until
from tests.test_agent_batch_recovery_501 import human, recovery_body
from tests.test_agent_generation_failures_401 import start_batch, wait_task
from tests.test_result_downloads_493 import Body


@pytest.fixture
def paid(tmp_path, monkeypatch):
    root = tmp_path / 'project-library'
    store = ProjectStore(root, snapshot_delay=0)
    monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', store)
    monkeypatch.setattr(main, 'API_PROVIDERS_FILE', str(tmp_path / 'providers.json'))
    monkeypatch.setattr(main, 'API_ENV_FILE', str(tmp_path / 'API' / '.env'))
    monkeypatch.setenv('API_PROVIDER_D560_KEY', '')
    # Exercise the real credential store without making these transport tests depend on Windows DPAPI.
    fixture_key = 'fixture-only-560'
    ciphertext = b'fixture-dpapi-d560'
    monkeypatch.setattr(secret_store, '_crypt_protect', {fixture_key.encode(): ciphertext}.__getitem__)
    monkeypatch.setattr(secret_store, '_crypt_unprotect', {ciphertext: fixture_key.encode()}.__getitem__)
    posts, gets, responses, events, originals, get_failures = [], [], Queue(), Queue(), {}, set()

    def receive(request):
        assert request.method == 'POST'
        assert str(request.url) == 'https://fixture-560.invalid/v1/images/generations'
        assert request.headers['authorization'] == 'Bearer fixture-only-560'
        body = json.loads(request.content)
        assert body['model'] == 'synthetic-model-560' and body.get('n', 1) == 1
        assert not any(body.get(field) for field in ('image', 'images', 'reference_images', 'mask'))
        posts.append((body['prompt'], body['model'], body.get('n', 1)))
        status, error = responses.get_nowait() if not responses.empty() else (0, None)
        if status and status != 200:
            return httpx.Response(status, json={'error': error}, headers={'Retry-After': '0'})
        buffer = io.BytesIO()
        Image.new('RGB', (8, 8), (len(posts), 90, 180)).save(buffer, 'PNG')
        image = buffer.getvalue()
        originals[len(posts)] = image
        if status == 200:
            return httpx.Response(200, json={'data': [{'url': f'https://media.fixture-560.invalid/{len(posts)}'}]})
        return httpx.Response(200, json={'data': [{'b64_json': base64.b64encode(image).decode()}]})

    def download(request):
        assert request.method == 'GET' and request.headers['host'] == 'media.fixture-560.invalid'
        assert request.url.host == '93.184.216.34'
        original = int(request.url.path[1:])
        gets.append(original)
        if original in get_failures:
            return httpx.Response(503)
        return httpx.Response(200, stream=Body(originals[original]), headers={'content-type': 'image/png'})

    async def resolve(host, port):
        assert (host, port) == ('media.fixture-560.invalid', 443)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('93.184.216.34', port))]

    original_client = image_transport.create_image_transport_client

    def download_client(*args, **options):
        assert options['phase_tag'] == 'download'
        return original_client(*args, transport=httpx.MockTransport(download), **options)

    monkeypatch.setattr(core, '_resolve_generation_host', resolve)
    monkeypatch.setattr(image_transport, 'create_image_transport_client', download_client)

    def transport(provider, **options):
        assert provider['base_url'] == 'https://fixture-560.invalid/v1'
        return httpx.AsyncClient(transport=httpx.MockTransport(receive), timeout=options['timeout'])

    monkeypatch.setattr(generation, '_create_image_transport_client', transport)
    tab = object()
    try:
        with TestClient(main.app, base_url='http://localhost', headers={'Origin': 'http://localhost'}) as client:
            revision = client.get('/api/providers').json()['revision']
            provider = client.put('/api/providers', json={'revision': revision, 'providers': [{
                'id': 'd560', 'base_url': 'https://fixture-560.invalid/v1', 'enabled': True, 'primary': True,
                'api_key': fixture_key, 'protocol': 'openai', 'image_request_mode': 'openai-json', 'image_models': ['synthetic-model-560'],
                'image_model_capabilities': {'synthetic-model-560': {
                    'arbitrary_size': True, 'resolutions': ['1k'], 'aspect_ratios': ['1:1'],
                }},
            }]})
            assert provider.status_code == 200, provider.text
            project = client.post('/api/project-library', json={'name': 'D560 synthetic project'})
            assert project.status_code == 200, project.text
            pid = project.json()['project']['id']
            register_project_session(tab, pid)
            session = AgentSession(project_id=pid, node_id='actor', autonomy='standard')
            session._current_turn_id = 'd560-test-turn'

            async def observe(_session, event):
                events.put(event)

            session.event_handlers.append(observe)
            monkeypatch.setitem(agent_host_manager.sessions, f'{pid}:actor', session)
            state = SimpleNamespace(client=client, pid=pid, root=root, events=events, posts=posts, gets=gets,
                                    responses=responses, originals=originals, get_failures=get_failures)
            set_nodes(state, 3)
            yield state
    finally:
        unregister_project_session(tab)
        store.close()


def set_nodes(paid, count):
    response = paid.client.patch(f'/api/project-library/{paid.pid}/canvas', json={
        'base_revision': paid_batch_canvas(paid)['revision'],
        'mutations': [{'op': 'upsert_node', 'node': {'id': 'actor', 'type': 'smart-agent'}}] + [
            {'op': 'upsert_node', 'node': {'id': node, 'type': 'smart-image', 'prompt': prompt,
                                         'runSettings': {'provider_id': 'd560', 'model': 'synthetic-model-560',
                                                         'routingMode': 'manual', 'count': n, 'ratio': 'square'}}}
            for node, prompt, n in [('b', 'D560 primary', count), ('a', 'D560 remaining', 1)]],
    })
    assert response.status_code == 200, response.text


def paid_batch_canvas(paid):
    response = paid.client.get(f'/api/project-library/{paid.pid}')
    assert response.status_code == 200, response.text
    return response.json()['canvas']


def assert_paid_batch_posts(paid, *prompts):
    assert paid.posts == [(prompt, 'synthetic-model-560', 1) for prompt in prompts]


def assert_partial(paid, status, failure):
    row = status['items'][0]
    assert row['status'] == 'partial_failed' and row['output_count'] == '2/3', row
    assert row['failure']['code'] == failure and row['attempts'] == 1
    task = wait_task(paid, row['task_id'])
    assert task['status'] == 'failed' and task['failure']['code'] == failure
    opened = paid_batch_canvas(paid)
    history = next(r for r in opened['history'] if r['task_id'] == row['task_id'])
    node = next(n for n in opened['nodes'] if n['id'] == row['result_node_id'])
    assert history['status'] == 'failed' and history['replay_safe'] is False
    assert not node.get('pendingTasks') and not node['running']

    def occurrences(entries):
        return {(entry['output_id'], entry['output_order'], entry['asset_id']) for entry in entries}

    assert len(occurrences(node['images'])) == 2
    assert occurrences(node['images']) == occurrences(history['outputs'])
    assert occurrences(node['images']) == occurrences(task['result']['history_record']['outputs'])
    assert_originals(paid, node['images'], [paid.originals[i] for i in (1, 3)])
    return row, history, node


def assert_originals(paid, images, originals):
    media = paid.client.get(f'/api/project-library/{paid.pid}/media')
    assert media.status_code == 200, media.text
    received = []
    for item in images:
        asset = item['asset_id']
        assert asset in media.text
        reply = paid.client.get(f'/api/project-library/{paid.pid}/media/{asset}')
        assert reply.status_code == 200 and reply.headers['content-type'] == 'image/png'
        received.append(reply.content)
    assert sorted(received) == sorted(originals)


def test_partial_paid_retry_confirms_and_only_posts_missing_count(paid, monkeypatch):
    for outcome in [(0, None), (400, {'code': 'content_policy_violation'}), (0, None)]:
        paid.responses.put(outcome)
    batch = start_batch(paid)
    status = status_until(paid, batch, lambda s: s['status'] == 'done')
    assert status['approved_count'] == status['spent'] == 3
    assert_paid_batch_posts(paid, *['D560 primary'] * 3)
    row, original_history, original_node = assert_partial(paid, status, 'CONTENT_REJECTED')
    assert row['can_retry'] is True
    body = recovery_body(status, row)
    for approved in (False, True):
        response = human(paid, batch, 'retry', body)
        assert response.status_code == 200, response.text
        gate = wait_for_batch(paid.events.get)
        assert gate['confirm_id'] == response.json()['confirm_id'] and gate['tool'] == 'generate.retry'
        assert gate['params']['n'] == 1 and gate['params']['task_id'] == row['task_id']
        assert_paid_batch_posts(paid, *['D560 primary'] * 3)
        confirm(paid, gate, approved)
        assert wait_for_batch(paid.events.get)['type'] == 'confirm_resolved'
        status = status_until(paid, batch, lambda s: not s['items'][0]['retry_pending'])
        if not approved:
            assert status['items'][0]['can_retry'] is True
            assert_paid_batch_posts(paid, *['D560 primary'] * 3)
    current, = status['items']
    assert current['status'] == 'partial_failed' and current['output_count'] == '2/3' and not current['can_retry']
    assert status['spent'] == 3
    assert current['retry_result']['status'] == 'succeeded'
    retry_id = current['retry_result']['task_id']
    assert retry_id != row['task_id']
    assert_paid_batch_posts(paid, *['D560 primary'] * 4)
    task = wait_task(paid, retry_id)
    assert task['status'] == 'succeeded'
    reopened = ProjectStore(paid.root, snapshot_delay=0)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(main, 'FIREFLY_PROJECT_STORE', reopened)
            settled = paid_batch_canvas(paid)
            first, retry = settled['history']
            assert first == original_history
            old_node = next(n for n in settled['nodes'] if n['id'] == original_node['id'])
            assert old_node['images'] == original_node['images']
            assert retry['status'] == 'succeeded' and retry['retry_parent_id'] == row['task_id']
            assert retry['request_payload']['n'] == 1
            assert not {out['output_id'] for out in first['outputs']} & {out['output_id'] for out in retry['outputs']}
            assert_originals(paid, old_node['images'], [paid.originals[i] for i in (1, 3)])
            assert_originals(paid, retry['outputs'], [paid.originals[4]])
    finally:
        reopened.close()


def test_downloaded_url_siblings_do_not_erase_provider_partial_failure(paid):
    for outcome in [(200, None), (429, {'code': 'insufficient_quota'}), (200, None)]:
        paid.responses.put(outcome)
    batch = start_batch(paid, ('b', 'a'))
    status = status_until(paid, batch, lambda s: s['status'] in ('paused', 'done'))
    assert status['status'] == 'paused' and status['items'][1]['status'] == 'queued'
    assert_paid_batch_posts(paid, *['D560 primary'] * 3)
    assert sorted(paid.gets) == [1, 3]
    row, record, _ = assert_partial(paid, status, 'QUOTA_EXHAUSTED')
    assert row['can_retry'] is True
    assert record['download']['status'] == 'succeeded' and record['download']['downloaded'] == 2


def test_quota_partial_survives_transient_accepted_url_retrieval(paid):
    for outcome in [(200, None), (429, {'code': 'insufficient_quota'}), (0, None)]:
        paid.responses.put(outcome)
    paid.get_failures.add(1)
    batch = start_batch(paid, ('b', 'a'))
    status = status_until(paid, batch, lambda s: s['status'] in ('paused', 'done'))
    assert_paid_batch_posts(paid, *['D560 primary'] * 3)
    assert paid.gets == [1] * 4
    assert status['status'] == 'paused' and status['reason'] == 'QUOTA_EXHAUSTED', status
    row, remaining = status['items']
    assert remaining['status'] == 'queued' and remaining['attempts'] == 0
    assert row['status'] == 'partial_failed' and row['output_count'] == '1/3' and not row['can_retry']
    assert row['failure']['code'] == 'QUOTA_EXHAUSTED' and row['retrieval']['generates'] is False
    task = wait_task(paid, row['task_id'])
    assert task['status'] == 'download_failed' and task['failure']['code'] == 'RESULT_DOWNLOAD_FAILED'
    record = task['result']['history_record']
    assert record['replay_safe'] is False and record['failure']['code'] == 'QUOTA_EXHAUSTED'
    only, = record['outputs']
    node = next(n for n in paid_batch_canvas(paid)['nodes'] if n['id'] == row['result_node_id'])
    assert len(node['images']) == 1 and node['images'][0]['output_id'] == only['output_id']
    assert_originals(paid, node['images'], [paid.originals[3]])
    assert human(paid, batch, 'retry', recovery_body(status, row)).json()['detail']['code'] == 'RETRY_UNSAFE'
    assert rest(paid, 'retry', {'task_id': row['task_id']})[1]['detail']['code'] == 'RETRY_UNSAFE'
    assert paid.events.empty()

    paid.get_failures.clear()
    download = f"/api/project-library/{paid.pid}/image-result-downloads/{record['id']}"
    selected = [item['id'] for item in row['retrieval']['items'] if item['can_retrieve']]
    assert len(selected) == 1
    reply = paid.client.post(download + '/redownload', json={'item_ids': selected})
    assert reply.status_code == 200 and reply.json()['status'] == 'succeeded', reply.text
    return_status = paid.client.get(download)
    assert return_status.status_code == 200 and return_status.json()['status'] == 'succeeded'
    assert paid.client.post(download + '/redownload', json={'item_ids': selected}).json() == return_status.json()
    assert paid.gets == [1] * 5
    assert_paid_batch_posts(paid, *['D560 primary'] * 3)
    project_task = paid.client.get(f"/api/project-library/{paid.pid}/image-generation-tasks/{row['task_id']}")
    assert project_task.status_code == 200 and project_task.json()['status'] == 'failed'
    assert project_task.json()['download']['status'] == 'succeeded'
    terminal = wait_task(paid, row['task_id'])
    assert terminal['status'] == 'failed' and terminal['failure']['code'] == 'QUOTA_EXHAUSTED'
    history = terminal['result']['history_record']
    assert history['status'] == 'failed' and history['id'] == record['id']
    assert history['download']['status'] == 'succeeded' and history['download']['downloaded'] == 2
    assert only in history['outputs']
    node = next(n for n in paid_batch_canvas(paid)['nodes'] if n['id'] == row['result_node_id'])
    assert not node.get('pendingTasks') and not node['running']
    assert {out['output_id'] for out in node['images']} == {out['output_id'] for out in history['outputs']}
    assert_originals(paid, node['images'], [paid.originals[1], paid.originals[3]])
    recovered = human(paid, batch).json()
    assert recovered['status'] == 'paused' and recovered['items'][1] == remaining
    row = recovered['items'][0]
    assert row['status'] == 'partial_failed' and row['output_count'] == '2/3' and row['can_retry']
    assert 'retrieval' not in row
    retry = human(paid, batch, 'retry', recovery_body(recovered, row))
    gate = wait_for_batch(paid.events.get)
    assert retry.status_code == 200 and gate['confirm_id'] == retry.json()['confirm_id']
    assert gate['tool'] == 'generate.retry' and gate['params']['n'] == 1
    assert_paid_batch_posts(paid, *['D560 primary'] * 3)
    confirm(paid, gate, True)
    assert wait_for_batch(paid.events.get)['type'] == 'confirm_resolved'
    status = status_until(paid, batch, lambda s: bool(s['items'][0].get('retry_result')))
    assert status['items'][0]['retry_result']['status'] == 'succeeded'
    assert_paid_batch_posts(paid, *['D560 primary'] * 4)
    assert wait_task(paid, row['task_id'])['result']['history_record'] == history


@pytest.mark.parametrize('status_code,error,code', [
    (402, {'message': 'Payment Required'}, 'QUOTA_EXHAUSTED'),
    (429, {'code': 'insufficient_quota'}, 'QUOTA_EXHAUSTED'),
    (429, {'code': 'rate_limit_exceeded', 'type': 'insufficient_quota'}, 'QUOTA_EXHAUSTED'),
    (401, {'code': 'invalid_api_key'}, 'INVALID_API_KEY'),
])
def test_explicit_provider_failure_pauses_unstarted_rows(paid, status_code, error, code):
    for outcome in [(0, None), (status_code, error), (0, None)]:
        paid.responses.put(outcome)
    batch = start_batch(paid, ('b', 'a'))
    status = status_until(paid, batch, lambda s: s['status'] in ('paused', 'done'))
    assert status['status'] == 'paused' and status['reason'] == code, status
    assert_paid_batch_posts(paid, *['D560 primary'] * 3)
    assert status['approved_count'] == 4 and status['spent'] == 3
    remaining = status['items'][1]
    assert remaining['status'] == 'queued' and remaining['attempts'] == 0 and remaining['task_id'] is None
    assert human(paid, batch).json() == status
    assert_partial(paid, status, code)


@pytest.mark.parametrize('provider_status,error,failure', [
    (400, {'message': 'An unclassified provider error'}, 'UNKNOWN'),
    (429, {'code': 'rate_limit_exceeded', 'message': 'Not an insufficient_quota response'}, 'RATE_LIMITED'),
    (429, {'code': 'rate_limit_exceeded', 'task_id': 'synthetic-accepted'}, 'RATE_LIMITED'),
])
def test_partial_never_replays_ambiguous_paid_slots(paid, provider_status, error, failure):
    for outcome in [(0, None), (provider_status, error), (0, None)]:
        paid.responses.put(outcome)
    batch = start_batch(paid, ('b', 'a'))
    status = status_until(paid, batch, lambda s: s['status'] in ('paused', 'done'))
    assert status['status'] == 'done' and status['items'][1]['status'] == 'succeeded'
    assert_paid_batch_posts(paid, *['D560 primary'] * 3, 'D560 remaining')
    row, _, _ = assert_partial(paid, status, failure)
    if provider_status == 400 or 'task_id' in error:
        assert row['can_retry'] is False
        assert human(paid, batch, 'retry', recovery_body(status, row)).json()['detail']['code'] == 'RETRY_UNSAFE'
        assert rest(paid, 'retry', {'task_id': row['task_id']})[1]['detail']['code'] == 'RETRY_UNSAFE'
        assert paid.events.empty()
    else:
        assert row['can_retry'] is True


def test_ordinary_429_keeps_current_entire_rejection_retry(paid):
    set_nodes(paid, 1)
    paid.responses.put((429, {'code': 'rate_limit_exceeded'}))
    batch = start_batch(paid)
    status = status_until(paid, batch, lambda s: s['status'] == 'done')
    row, = status['items']
    assert row['status'] == 'succeeded' and row['attempts'] == 2
    assert row['last_failure']['code'] == 'RATE_LIMITED'
    assert_paid_batch_posts(paid, 'D560 primary', 'D560 primary')
    assert wait_task(paid, row['task_id'])['status'] == 'succeeded'
