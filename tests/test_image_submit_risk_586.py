"""#586: an unsent image POST is not a possibly charged submission."""
import asyncio
from contextlib import asynccontextmanager
import io
import json
from queue import Queue
import socket
import time
from unittest.mock import AsyncMock

import httpx
from fastapi.testclient import TestClient
from PIL import Image
import pytest

import main
from app.project_sessions import register_project_session, unregister_project_session
from app.routers import api_agent_tools, api_project_library as project_library
from app.services import _base, agent_host, generation, image_transport
from firefly_projects import ProjectStore


_PROVIDER_586 = 'offline-586'
_MODEL_586 = 'synthetic-586-image'
_KEY_586 = 'synthetic-586-key'
_PROMPT_586 = 'Draw a synthetic test image #586'
_ORIGIN_586 = 'http://127.0.0.1'
_UNSENT_586 = '无法连接服务商（网络或 DNS 问题），请求没有发出，未扣费，可以直接重新生成。'
_DNS_SECRET_586 = 'private-586-dns-token'
_SIGNED_URL_586 = 'https://private-586.invalid/image?sig=private-586-signature'
_UNSENT_CASES_586 = {
    'dns': (httpx.ConnectError, f'[Errno 11001] getaddrinfo failed; token={_DNS_SECRET_586}; '
                               f'{_SIGNED_URL_586}; Bearer {_KEY_586}', 'getaddrinfo failed'),
    'refused': (httpx.ConnectError, '[WinError 10061] connection refused', 'connection refused'),
    'connect-timeout': (httpx.ConnectTimeout, 'TCP connect timed out', 'TCP connect timed out'),
    'pool-timeout': (httpx.PoolTimeout, 'waiting for the connection pool timed out', 'connection pool timed out'),
}
_AMBIGUOUS_CASES_586 = {
    'read-timeout': (httpx.ReadTimeout, 'timed out waiting for response'),
    'send-interrupted': (httpx.WriteError, 'connection reset during request body send'),
    'gateway-502': (None, 'synthetic upstream gateway failure'),
}


@pytest.fixture
def browser_project_586(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path / 'projects-586', snapshot_delay=0)
    monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', store)
    monkeypatch.setattr(project_library, '_app_main', main)
    monkeypatch.setattr(_base, '_main_bound_module', main)
    monkeypatch.setattr(project_library.manager, 'broadcast_canvas_updated', AsyncMock())
    monkeypatch.setattr(main, 'provider_env_key_value', lambda pid: _KEY_586 if pid == _PROVIDER_586 else '')
    monkeypatch.setattr(generation, 'load_upstream_direct', lambda: False)
    provider = {
        'id': _PROVIDER_586, 'name': 'Offline #586', 'base_url': 'https://provider-586.invalid/v1',
        'enabled': True, 'primary': True, 'protocol': 'openai', 'image_request_mode': 'openai',
        'image_models': [_MODEL_586], 'image_model_capabilities': {
            _MODEL_586: {'arbitrary_size': True, 'resolutions': ['1k'], 'aspect_ratios': ['1:1']},
        },
    }
    monkeypatch.setattr(main, 'load_api_providers', lambda **_: [provider])
    project = BrowserImageProject586(store, provider)
    try:
        yield project
    finally:
        with main.CANVAS_TASK_LOCK:
            for task_id in project.tasks:
                main.CANVAS_TASKS.pop(task_id, None)
            main.PROJECT_IMAGE_GENERATION_ORPHANS.pop(project.pid, None)
        store.close()


class BrowserImageProject586:
    def __init__(self, store, provider):
        self.store, self.provider = store, provider
        self.pid = store.create_project('Synthetic project #586')['id']
        self.url = f'/api/project-library/{self.pid}'
        self.tasks = []
        with io.BytesIO() as png:
            Image.new('RGB', (8, 8), 'blue').save(png, 'PNG')
            self.reference = store.import_media(self.pid, png.getvalue(), 'reference-586.png', 'image/png')
        canvas = store.apply_mutations(self.pid, [{'op': 'upsert_node', 'node': {
            'id': 'result', 'type': 'smart-image', 'images': [], 'x': 30, 'y': 20,
        }}], base_revision=0)
        self.revision = canvas['revision']

    async def submit(self, mode, *, count=1):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                     base_url=_ORIGIN_586, headers={'Origin': _ORIGIN_586}) as client:
            response = await client.post(self.url + '/image-generation-tasks', json={
                'prompt': _PROMPT_586, 'routing_mode': 'manual', 'provider_id': _PROVIDER_586,
                'model': _MODEL_586, 'size': '1024x1024', 'quality': 'high', 'n': count,
                'reference_asset_ids': [self.reference['asset_id']] if mode == 'edits' else [],
                'result_node_id': 'result', 'base_revision': self.revision,
            })
            assert response.status_code == 202, response.text
            task_id = response.json()['task_id']
            self.tasks.append(task_id)
            with main.CANVAS_TASK_LOCK:
                worker = main.PROJECT_IMAGE_GENERATION_FUTURES.get(task_id)
            if worker is not None:
                await asyncio.wait_for(asyncio.shield(asyncio.wrap_future(worker)), 12)
            task_url = f'{self.url}/image-generation-tasks/{task_id}'
            response = await client.get(task_url + '?recover=0')
            assert response.status_code == 200, response.text
            task = response.json()
            with main.CANVAS_TASK_LOCK:
                main.CANVAS_TASKS.pop(task_id, None)
            recovered = await client.get(task_url + '?recover=1')
            assert recovered.status_code == 200, recovered.text
        return task, recovered.json(), self.failed_history(task_id)

    def failed_history(self, task_id):
        reader = ProjectStore(self.store.root, snapshot_delay=0)
        try:
            canvas = reader.canvas(self.pid)
        finally:
            reader.close()
        history, = [row for row in canvas['history'] if row.get('task_id') == task_id]
        assert not any(pending.get('taskId') == task_id for node in canvas['nodes']
                       for pending in node.get('pendingTasks') or [])
        assert not history['outputs']
        return history


class ImageFailureTransport586(httpx.AsyncBaseTransport):
    def __init__(self, mode, failures):
        self.expected_url = httpx.URL(f'https://provider-586.invalid/v1/images/{mode}')
        self.failures = iter(failures)
        self.attempted, self.received = [], []
        self.peer = httpx.MockTransport(self._receive)

    async def handle_async_request(self, request):
        assert request.url == self.expected_url and request.method == 'POST'
        assert request.headers['authorization'] == f'Bearer {_KEY_586}'
        self.attempted.append((request.method, request.url.path))
        failure = next(self.failures, None)
        assert failure is not None, 'unexpected image POST replay'
        if failure in _UNSENT_CASES_586 or failure == 'sdk-final':
            error_type, diagnostic, _ = _UNSENT_CASES_586['dns' if failure == 'sdk-final' else failure]
            error = error_type(diagnostic, request=request)
            if failure == 'sdk-final':
                error._image_transport_final = True
            raise error
        request.extensions['fixture_failure_586'] = failure
        return await self.peer.handle_async_request(request)

    def _receive(self, request):
        self.received.append((request.method, request.url.path))
        error_type, diagnostic = _AMBIGUOUS_CASES_586[request.extensions['fixture_failure_586']]
        if error_type:
            raise error_type(diagnostic, request=request)
        return httpx.Response(502, json={'error': {'message': diagnostic}})


@pytest.fixture
def image_mock_route_586(monkeypatch, browser_project_586):
    _image_connect_guard_586(monkeypatch)
    real_client = image_transport.create_image_transport_client

    def install(mode, *failures, legacy_adapter=False):
        transport = ImageFailureTransport586(mode, failures)

        def offline_client(*args, **kwargs):
            if legacy_adapter:
                # Mirror the trajectory adapter's raw failures, separate from the SDK-owned retry budget.
                return httpx.AsyncClient(transport=transport, trust_env=False, timeout=kwargs.get('timeout'))
            return real_client(*args, **kwargs, transport=transport, trust_env=False)

        monkeypatch.setattr(generation, '_create_image_transport_client', offline_client)
        return transport

    return install


def _assert_unsent_task_586(task, recovered, history, diagnostic):
    assert all(row['status'] == 'failed' for row in (task, recovered, history))
    assert task['error'] == recovered['error'] == history['error'] == _UNSENT_586
    assert history['submission_unknown'] is False
    assert not task.get('can_recover') and not recovered.get('can_recover')
    _assert_diagnostic_586(history, diagnostic, task, recovered)


def _assert_diagnostic_586(history, diagnostic, *public_rows):
    raw = history['details']['raw']
    assert diagnostic in raw and len(raw) <= 500
    serialized = json.dumps((history, *public_rows), ensure_ascii=False)
    for forbidden in (_DNS_SECRET_586, _KEY_586, 'private-586.invalid', 'private-586-signature'):
        assert forbidden not in serialized


def _assert_not_all_unsent_586(message):
    assert message and all(phrase not in message for phrase in ('未扣费', '请求没有发出', '可以直接重新生成'))


@pytest.mark.parametrize('mode', ['edits', 'generations'])
@pytest.mark.parametrize('failure', _UNSENT_CASES_586)
def test_586_browser_unsent_image_failure(browser_project_586, image_mock_route_586, mode, failure):
    transport = image_mock_route_586(mode, failure)
    task, recovered, history = asyncio.run(browser_project_586.submit(mode))
    assert transport.attempted == [('POST', f'/v1/images/{mode}')]
    assert transport.received == []
    print(f'{mode}/{failure}: POST attempts={len(transport.attempted)}, upstream received=0, '
          f'history submission_unknown={history.get("submission_unknown")}, error={history["error"]}')
    _assert_unsent_task_586(task, recovered, history, _UNSENT_CASES_586[failure][2])


@pytest.mark.parametrize('mode', ['edits', 'generations'])
@pytest.mark.parametrize('failure', _AMBIGUOUS_CASES_586)
def test_586_browser_ambiguous_image_failure_does_not_replay(browser_project_586, image_mock_route_586, mode, failure):
    transport = image_mock_route_586(mode, failure)
    task, recovered, history = asyncio.run(browser_project_586.submit(mode))
    assert transport.attempted == transport.received == [('POST', f'/v1/images/{mode}')]
    assert all(row['status'] == 'failed' for row in (task, recovered, history))
    assert task['error'] == recovered['error'] == history['error']
    _assert_not_all_unsent_586(task['error'])
    assert history.get('submission_unknown') is not False
    if mode == 'edits':
        assert '可能已扣费' in task['error'] or '请先核对服务商任务与用量' in task['error']
    print(f'{mode}/{failure}: POST attempts=1, upstream received=1, error={history["error"]}')


@pytest.mark.parametrize('mode', ['edits', 'generations'])
def test_586_browser_mixed_batch_cannot_claim_all_unsent(browser_project_586, image_mock_route_586, mode):
    transport = image_mock_route_586(mode, 'dns', 'read-timeout')
    task, recovered, history = asyncio.run(browser_project_586.submit(mode, count=2))
    post = ('POST', f'/v1/images/{mode}')
    assert transport.attempted == [post, post] and transport.received == [post]
    for row in (task, recovered, history):
        assert row['status'] == 'failed'
        _assert_not_all_unsent_586(row['error'])
    assert history.get('submission_unknown') is not False
    print(f'browser/{mode}/mixed: POST attempts=2, upstream received=1, error={history["error"]}')


@pytest.fixture
def agent_batch_586(browser_project_586, monkeypatch):
    @asynccontextmanager
    async def offline_lifespan_586(_app):
        # Agent approval schedules work on this loop; runtime services are not needed.
        yield

    monkeypatch.setattr(main.app.router, 'lifespan_context', offline_lifespan_586)
    monkeypatch.setattr(agent_host, '_app_main', main)
    monkeypatch.setattr(api_agent_tools, '_app_main', main)
    project = browser_project_586
    tab = object()
    register_project_session(tab, project.pid)
    session = agent_host.AgentSession(project_id=project.pid, node_id='actor', autonomy='standard')
    session._current_turn_id = 'offline-586-turn'
    events = Queue()

    async def observe(_session, event):
        events.put(event)

    session.event_handlers.append(observe)
    monkeypatch.setitem(agent_host.agent_host_manager.sessions, f'{project.pid}:actor', session)
    try:
        with TestClient(main.app, base_url=_ORIGIN_586, headers={'Origin': _ORIGIN_586}) as client:
            yield AgentImageBatch586(project, client, events)
    finally:
        unregister_project_session(tab)
        api_agent_tools.reset_generation_counts(project.pid)


class AgentImageBatch586:
    def __init__(self, project, client, events):
        self.project, self.client, self.events = project, client, events
        self.url = f'/api/projects/{project.pid}'
        self.headers = {'X-Agent-Project': project.pid}

    def invoke(self, name, body):
        response = self.client.post(f'{self.url}/generate/{name}?agent_node_id=actor', json=body,
                                    headers=self.headers)
        assert response.status_code == 200, response.text
        return response.json()

    def submit(self, mode, *, count, max_retries=3):
        reference = self.project.reference['asset_id']
        nodes = [{'id': 'actor', 'type': 'smart-agent'},
                 {'id': 'result', 'type': 'smart-image', 'prompt': _PROMPT_586, 'runSettings': {
                     'routingMode': 'manual', 'provider_id': _PROVIDER_586, 'model': _MODEL_586,
                     'count': count, 'ratio': 'square',
                 }}]
        if mode == 'edits':
            nodes.append({'id': 'source', 'type': 'smart-image', 'images': [{'asset_id': reference}]})
        changes = [{'op': 'upsert_node', 'node': node} for node in nodes]
        if mode == 'edits':
            changes.append({'op': 'upsert_edge', 'edge': {
                'id': 'ref-586', 'kind': 'input', 'agentRef': True, 'from': 'source', 'to': 'result',
                'order': 1, 'role': 'product', 'enabled': True, 'asset_id': reference,
            }})
        self.project.store.apply_mutations(self.project.pid, changes, base_revision=self.project.revision)
        preview = self.invoke('preflight', {'node_ids': ['result']})
        assert not preview['blockers'] and preview['total_images'] == count, preview
        receipt = self.invoke('request_batch', {'preflight_id': preview['preflight_id'], 'max_retries': max_retries})
        event = self.events.get(timeout=3)
        assert event['type'] == 'confirm'
        response = self.client.post(f'{self.url}/agent-nodes/actor/confirm', headers=self.headers,
                                    json={'confirm_id': event['confirm_id'], 'approved': True})
        assert response.status_code == 200, response.text
        assert self.events.get(timeout=3)['type'] == 'confirm_resolved'
        deadline = time.monotonic() + 45
        while True:
            batch = self.invoke('batch_status', {'batch_id': receipt['batch_id'], 'wait_seconds': .1})
            if batch['status'] == 'done':
                break
            assert time.monotonic() < deadline, batch
        row, = batch['items']
        assert row['status'] == 'failed', row
        task_id = row['task_id']
        self.project.tasks.append(task_id)
        response = self.client.get(f'{self.url}/generate/tasks/{task_id}', headers=self.headers)
        assert response.status_code == 200, response.text
        return row, response.json(), self.project.failed_history(task_id)


@pytest.mark.parametrize('mode', ['edits', 'generations'])
@pytest.mark.parametrize('scenario,failures,count,max_retries,attempts,received', [
    ('unsent', ('dns', 'dns'), 1, 3, 2, 0),
    ('no-budget', ('dns',), 1, 0, 1, 0),
    ('sdk-exhausted', ('sdk-final',), 1, 3, 1, 0),
    ('mixed', ('dns', 'read-timeout'), 2, 3, 1, 1),
    ('read-timeout', ('read-timeout',), 1, 3, 1, 1),
    ('send-interrupted', ('send-interrupted',), 1, 3, 1, 1),
    ('gateway-502', ('gateway-502',), 1, 3, 1, 1),
], ids=['unsent', 'no-budget', 'sdk-exhausted', 'mixed', 'read-timeout', 'send-interrupted', 'gateway-502'])
def test_586_agent_preserves_only_the_unsent_retry(agent_batch_586, image_mock_route_586, mode, scenario,
                                                    failures, count, max_retries, attempts, received):
    # An extra fixture response lets RED count any third POST instead of failing in the wire double.
    transport_failures = (*failures, 'dns') if scenario == 'unsent' else failures
    transport = image_mock_route_586(mode, *transport_failures, legacy_adapter=scenario != 'sdk-exhausted')
    row, task, history = agent_batch_586.submit(mode, count=count, max_retries=max_retries)
    post = ('POST', f'/v1/images/{mode}')
    assert row['attempts'] == attempts
    assert transport.attempted == [post] * len(failures) and transport.received == [post] * received
    assert task['status'] == history['status'] == 'failed'
    eligible = scenario in {'unsent', 'no-budget'}
    assert history['automatic_retry'] is eligible and history['replay_safe'] is eligible
    assert 'details' not in task['result']['history_record']
    print(f'agent/{mode}/{scenario}: POST attempts={len(transport.attempted)}, '
          f'upstream received={len(transport.received)}, history submission_unknown={history.get("submission_unknown")}, '
          f'failure={row["failure"]}')
    if received:
        for failure in (row['failure'], task['failure'], history['failure']):
            _assert_not_all_unsent_586(failure['message'])
    else:
        for failure in (row['failure'], task['failure'], history['failure']):
            assert failure['code'] == 'TRANSIENT' and failure['message'] == _UNSENT_586
        assert history['submission_unknown'] is False and history['image_submit_not_sent'] is True
        _assert_diagnostic_586(history, 'getaddrinfo failed', row, task)
        if attempts == 2:
            assert row['last_failure']['code'] == 'TRANSIENT'


def _image_connect_guard_586(monkeypatch, target=None):
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex
    real_getaddrinfo = socket.getaddrinfo
    real_socketpair = socket.socketpair

    def check(address):
        assert target is not None and address == target, f'unexpected outbound attempt {address!r}'

    def connect(sock, address):
        check(address)
        return real_connect(sock, address)

    def connect_ex(sock, address):
        check(address)
        return real_connect_ex(sock, address)

    def getaddrinfo(host, port, *args, **kwargs):
        assert (host, port) == target, f'unexpected outbound resolution {host!r}:{port}'
        return real_getaddrinfo(host, port, *args, **kwargs)

    def socketpair(*args, **kwargs):
        # Windows uses a stdlib loopback socketpair for the asyncio wakeup pipe.
        with monkeypatch.context() as local:
            local.setattr(socket.socket, 'connect', real_connect)
            local.setattr(socket.socket, 'connect_ex', real_connect_ex)
            return real_socketpair(*args, **kwargs)

    monkeypatch.setattr(socket.socket, 'connect', connect)
    monkeypatch.setattr(socket.socket, 'connect_ex', connect_ex)
    monkeypatch.setattr(socket, 'getaddrinfo', getaddrinfo)
    monkeypatch.setattr(socket, 'socketpair', socketpair)


def test_586_browser_image_edit_real_connection_refused(browser_project_586, monkeypatch):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as reserved:
        if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
            reserved.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        reserved.bind(('127.0.0.1', 0))
        host, port = reserved.getsockname()
        assert port != 3000
        assert reserved.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN) == 0
        browser_project_586.provider['base_url'] = f'http://{host}:{port}/v1'
        _image_connect_guard_586(monkeypatch, (host, port))
        real_client = image_transport.create_image_transport_client
        posts, traces = [], []

        async def trace(name, info):
            traces.append((name, info))

        async def record(request):
            assert (request.url.host, request.url.port) == (host, port)
            posts.append((request.method, request.url.path))
            request.extensions['trace'] = trace

        def offline_client(*args, **kwargs):
            return real_client(*args, **kwargs, trust_env=False, event_hooks={'request': [record]})

        monkeypatch.setattr(generation, '_create_image_transport_client', offline_client)
        task, recovered, history = asyncio.run(browser_project_586.submit('edits'))
        assert posts == [('POST', '/v1/images/edits')]
        connects = [info for name, info in traces if name == 'connection.connect_tcp.started']
        # #493 can retry a proven pre-send TCP failure; it must not send or replay a POST.
        assert 1 <= len(connects) <= 3
        assert all((info['host'], info['port']) == (host, port) for info in connects)
        assert [name for name, _ in traces] == ['connection.connect_tcp.started', 'connection.connect_tcp.failed'] * len(connects)
        print(f'POST attempts={posts}, TCP attempts={len(connects)} to {host}:{port}, upstream received=0, '
              f'history submission_unknown={history.get("submission_unknown")}, error={history["error"]}')
        diagnostic = str(traces[-1][1]['exception'])
        assert diagnostic
        _assert_unsent_task_586(task, recovered, history, diagnostic)
