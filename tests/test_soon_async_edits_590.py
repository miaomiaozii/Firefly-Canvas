"""#590: exercise the real paid image routes and Store with an offline provider."""
import asyncio
import base64
from contextlib import asynccontextmanager, contextmanager
from email import policy
from email.parser import BytesParser
import io
from pathlib import Path
from queue import Queue
import re
import socket
import time

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

import main
from app.project_sessions import register_project_session, unregister_project_session
from app.routers import api_agent_tools
from app.services import agent_host, generation, image_transport
from firefly_projects import ProjectStore
from tests.test_agent_batch_400 import status_until
from tests.test_agent_generation_failures_401 import start_batch


_SOON = 'https://api.soonstudio.ai/v1'
_PROVIDER = 'offline-590'
_MODEL = 'synthetic-590-image'
_KEY = 'synthetic-590-key'
_PROMPT = 'Draw a synthetic test image'
_UPSTREAM_TASK = 'offline-paid-task-590'
_POLL_PATH = f'/v1/images/tasks/{_UPSTREAM_TASK}'
_ASSET_HOST = 'result-590.invalid'
_ASSET_IP = '93.184.216.34'
_ASSET_PATH = '/paid-result.png'
_RESULT_URL = f'https://{_ASSET_HOST}{_ASSET_PATH}'
_ROUTING_HEADERS = {'x-studio-channel-group': 'default', 'x-studio-request-model': _MODEL}


def _png_590(color):
    buffer = io.BytesIO()
    Image.new('RGB', (9, 7), color).save(buffer, 'PNG')
    return buffer.getvalue()


def _multipart_590(request):
    content_type = request.headers['content-type']
    message = BytesParser(policy=policy.default).parsebytes(
        b'Content-Type: ' + content_type.encode('ascii') + b'\r\n\r\n' + request.content)
    assert message.is_multipart(), content_type
    assert int(request.headers['content-length']) == len(request.content)
    fields, files = {}, []
    for part in message.iter_parts():
        assert part.get_content_disposition() == 'form-data'
        name = part.get_param('name', header='Content-Disposition')
        payload = part.get_payload(decode=True)
        if part.get_filename() is None:
            assert name not in fields
            fields[name] = payload.decode('utf-8')
        else:
            files.append((name, part.get_filename(), part.get_content_type(), payload))
    return fields, files


class SoonAssetStream590(httpx.AsyncByteStream):
    def __init__(self, payload):
        self.payload = payload

    async def __aiter__(self):
        yield self.payload


class SoonEditsHarness590:
    def __init__(self, client, store, monkeypatch):
        self.client, self.store, self.monkeypatch = client, store, monkeypatch
        self.pid = store.create_project('Offline #590')['id']
        self.events = Queue()
        self.calls = []
        self.posts = []
        self.first_poll_pending = None
        self.poll_count = 0
        self.reference_bytes = _png_590('blue')
        self.output = _png_590('red')
        self.reference = store.import_media(self.pid, self.reference_bytes, 'reference-590.png', 'image/png')
        self.provider = {
            'id': _PROVIDER, 'name': 'Offline #590', 'base_url': _SOON, 'enabled': True,
            'primary': True, 'protocol': 'openai', 'image_request_mode': 'openai',
            'image_models': [_MODEL], 'image_model_capabilities': {
                _MODEL: {'arbitrary_size': True, 'resolutions': ['1k'], 'aspect_ratios': ['1:1']},
            },
        }
        self.result_shape = None
        self.transport_failure = None
        self.interrupt = False
        self.task_id = None
        nodes = [
            {'id': 'actor', 'type': 'smart-agent'},
            {'id': 'source', 'type': 'smart-image', 'images': [{'asset_id': self.reference['asset_id']}]},
            {'id': 'result', 'type': 'smart-image', 'prompt': _PROMPT, 'runSettings': {
                'routingMode': 'manual', 'provider_id': _PROVIDER, 'model': _MODEL, 'count': 1, 'ratio': 'square',
            }},
        ]
        edge = {'id': 'ref-590', 'kind': 'input', 'agentRef': True, 'from': 'source', 'to': 'result',
                'order': 1, 'role': 'product', 'enabled': True, 'asset_id': self.reference['asset_id']}
        canvas = store.apply_mutations(self.pid, [{'op': 'upsert_node', 'node': node} for node in nodes] +
                                       [{'op': 'upsert_edge', 'edge': edge}], base_revision=0)
        self.revision = canvas['revision']

    def submit_browser(self):
        response = self.client.post(f'/api/project-library/{self.pid}/image-generation-tasks', json={
            'prompt': _PROMPT, 'routing_mode': 'manual', 'provider_id': _PROVIDER, 'model': _MODEL,
            'size': '1024x1024', 'quality': 'high', 'reference_asset_ids': [self.reference['asset_id']],
            'result_node_id': 'result', 'base_revision': self.revision, 'n': 1,
        })
        assert response.status_code == 202, response.text
        self.task_id = response.json()['task_id']

    def read_browser_task(self, *, recover=False):
        url = f'/api/project-library/{self.pid}/image-generation-tasks/{self.task_id}'
        response = self.client.get(url if recover else f'{url}?recover=0')
        assert response.status_code == 200, response.text
        return response.json()

    def wait_browser(self):
        deadline = time.monotonic() + 12
        while True:
            task = self.read_browser_task()
            if task['status'] in {'succeeded', 'failed', 'timeout', 'cancelled'}:
                return task
            assert time.monotonic() < deadline, (task, self.calls)
            time.sleep(0.01)

    def run(self, entry):
        if entry == 'browser':
            self.submit_browser()
            return self.wait_browser()
        batch = start_batch(self, ('result',), max_retries=3)
        self.batch = status_until(self, batch, lambda data: data['status'] in {'done', 'paused'}, timeout=12)
        row, = self.batch['items']
        self.task_id = row['task_id']
        response = self.client.get(f'/api/projects/{self.pid}/generate/tasks/{self.task_id}',
                                   headers={'X-Agent-Project': self.pid})
        assert response.status_code == 200, response.text
        return response.json()

    def forget_browser_worker(self):
        deadline = time.monotonic() + 12
        while True:
            with main.CANVAS_TASK_LOCK:
                if self.task_id not in main.PROJECT_IMAGE_GENERATION_FUTURES:
                    main.CANVAS_TASKS.pop(self.task_id, None)
                    return
            assert time.monotonic() < deadline, self.calls
            time.sleep(0.01)

    def receive(self, request):
        self.calls.append((request.method, request.url))
        if request.method == 'POST':
            self.posts.append(request)
            if self.transport_failure == 'connect':
                raise httpx.ConnectError('connection error before response', request=request)
            if self.transport_failure == 'reset':
                raise httpx.WriteError('connection reset before response', request=request) from ConnectionResetError(
                    10054, 'connection reset by peer')
            # Return the captured ACK regardless of the opt-in so wire regressions cannot mask lifecycle failures.
            if self.result_shape is not None:
                return httpx.Response(200, json={'task_id': _UPSTREAM_TASK, 'status': 'IN_PROGRESS',
                                                 'pollUrl': _POLL_PATH})
            return httpx.Response(200, json={'data': [{'b64_json': base64.b64encode(self.output).decode('ascii')}]})
        if request.method == 'GET' and request.url.path == _POLL_PATH:
            self.poll_count += 1
            if self.poll_count == 1:
                # Read through an independent Store before returning any poll response; never flush the writer here.
                with self.reopen() as reader:
                    self.first_poll_pending = [(node['id'], item) for node in reader.canvas(self.pid)['nodes']
                                               for item in node.get('pendingTasks', [])]
                if self.interrupt:
                    raise asyncio.CancelledError
                return httpx.Response(200, json={'code': 'success', 'data': {'status': 'NOT_START'}})
            if self.result_shape == 'top-level':
                return httpx.Response(200, json={'status': 'SUCCESS', 'data': {'url': _RESULT_URL,
                                                                             'urls': [_RESULT_URL]}})
            if self.result_shape == 'nested':
                return httpx.Response(200, json={'code': 'success', 'data': {
                    'status': 'SUCCESS', 'data': {'data': [{'url': _RESULT_URL}]}, 'cost': 0.04,
                }})
        if request.method == 'GET' and request.url == httpx.URL(f'https://{_ASSET_IP}{_ASSET_PATH}'):
            assert request.headers['host'] == _ASSET_HOST
            assert 'authorization' not in request.headers
            # A streamed response supplies httpx's wire-byte counter to the real result download queue.
            return httpx.Response(200, stream=SoonAssetStream590(self.output), headers={
                'content-type': 'image/png', 'content-length': str(len(self.output)),
            })
        raise AssertionError(f'unexpected outbound call: {request.method} {request.url}')

    @contextmanager
    def reopen(self):
        reader = ProjectStore(self.store.root, snapshot_delay=0)
        try:
            yield reader
        finally:
            reader.close()

    def assert_post(self, expected_url, *, soon):
        post, = self.posts
        assert post.url == httpx.URL(expected_url), 'multipart POST URL must opt in only on the exact Soon endpoint'
        assert post.headers['authorization'] == f'Bearer {_KEY}'
        assert post.headers['accept'] == 'application/json'
        studio = {name: value for name, value in post.headers.items() if name.startswith('x-studio-')}
        if soon:
            assert re.fullmatch('ff-[0-9a-f]{32}', studio.pop('x-studio-task-id'))
        assert studio == (_ROUTING_HEADERS if soon else {})
        return post

    def assert_receipt(self, entry):
        (node_id, pending), = self.first_poll_pending or []
        assert pending['taskId'] == self.task_id
        receipt = pending['provider_task']
        assert set(receipt['slots']) == {'0'}
        assert receipt['slots']['0']['task_id'] == _UPSTREAM_TASK
        assert receipt['slots']['0']['model'] == _MODEL
        if entry == 'agent':
            assert receipt['agent_owner']['source_node_id'] == 'result'
            assert receipt['agent_owner']['op_id']
        else:
            assert node_id == 'result'

    def history_entry(self, reader):
        history, = [record for record in reader.canvas(self.pid)['history'] if record.get('task_id') == self.task_id]
        return history

    def assert_archived(self, task):
        assert task['status'] == 'succeeded', task
        with self.reopen() as reader:
            history = self.history_entry(reader)
            assert history['status'] == 'succeeded'
            output, = history['outputs']
            original = reader.media_record(self.pid, output['asset_id'])
            assert Path(original['path']).read_bytes() == self.output


@pytest.fixture
def soon_edits_590(tmp_path, monkeypatch):
    def refuse(*_args, **_kwargs):
        raise AssertionError('live network is forbidden in #590 tests')

    real_connect, real_socketpair = socket.socket.connect, socket.socketpair

    def self_pipe(*args, **kwargs):
        # Windows asyncio uses a stdlib loopback socketpair even with only in-process HTTP.
        with monkeypatch.context() as local:
            local.setattr(socket.socket, 'connect', real_connect)
            return real_socketpair(*args, **kwargs)

    def resolve(host, port, *_args, **_kwargs):
        assert (host, port) == (_ASSET_HOST, 443)
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', (_ASSET_IP, port))]

    monkeypatch.setattr(socket, 'socketpair', self_pipe)
    monkeypatch.setattr(socket.socket, 'connect', refuse)
    monkeypatch.setattr(socket.socket, 'connect_ex', refuse)
    monkeypatch.setattr(socket, 'getaddrinfo', resolve)

    @asynccontextmanager
    async def offline_lifespan(_app):
        # The same ASGI loop must service the Agent approval and its scheduled work without runtime services.
        yield

    monkeypatch.setattr(main.app.router, 'lifespan_context', offline_lifespan)
    store = ProjectStore(tmp_path / '590-projects', snapshot_delay=0)
    monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', store)
    # Legacy collection can alias main.py; the approval and paid worker must see the same isolated Store.
    monkeypatch.setattr(agent_host, '_app_main', main)
    monkeypatch.setattr(main, 'provider_env_key_value', lambda provider_id: _KEY if provider_id == _PROVIDER else '')
    monkeypatch.setattr(generation, 'load_upstream_direct', lambda: False)
    monkeypatch.setattr(generation, 'IMAGE_POLL_INTERVAL', 0.01)
    monkeypatch.setattr(generation, 'IMAGE_TASK_TIMEOUT', 5)
    with TestClient(main.app, base_url='http://localhost', headers={'Origin': 'http://localhost'}) as client:
        harness = SoonEditsHarness590(client, store, monkeypatch)
        monkeypatch.setattr(main, 'load_api_providers', lambda **_kwargs: [harness.provider])
        real_client = image_transport.create_image_transport_client

        def transport(provider=None, **options):
            options.update(transport=httpx.MockTransport(harness.receive), trust_env=False)
            return real_client(provider, **options)

        monkeypatch.setattr(generation, '_create_image_transport_client', transport)
        monkeypatch.setattr(image_transport, 'create_image_transport_client', transport)
        tab = object()
        register_project_session(tab, harness.pid)
        session = agent_host.AgentSession(project_id=harness.pid, node_id='actor', autonomy='standard')
        session._current_turn_id = 'offline-590-turn'

        async def observe(_session, event):
            harness.events.put(event)

        session.event_handlers.append(observe)
        monkeypatch.setitem(agent_host.agent_host_manager.sessions, f'{harness.pid}:actor', session)
        try:
            yield harness
        finally:
            unregister_project_session(tab)
            api_agent_tools.reset_generation_counts(harness.pid)
            harness.store.close()


@pytest.mark.parametrize(('entry', 'base_url', 'shape'), [
    pytest.param('browser', _SOON, 'top-level', id='browser-top-level-success'),
    pytest.param('agent', 'https://api.soonstudio.ai:443/v1', 'nested', id='agent-nested-success'),
])
def test_590_soon_edits_checkpoints_then_polls_without_resubmission(soon_edits_590, entry, base_url, shape):
    h = soon_edits_590
    h.provider['base_url'] = base_url
    h.result_shape = shape
    task = h.run(entry)
    post, = h.posts
    poll = ('GET', httpx.URL(f'{base_url[:-3]}{_POLL_PATH}'))
    assert h.calls == [('POST', post.url), poll, poll, ('GET', httpx.URL(f'https://{_ASSET_IP}{_ASSET_PATH}'))]
    h.assert_receipt(entry)
    h.assert_archived(task)
    with h.reopen() as reader:
        output, = h.history_entry(reader)['outputs']
        assert output['upstream_task_id'] == _UPSTREAM_TASK
        assert output['client_task_id'] == post.headers['x-studio-task-id']
    if entry == 'agent':
        assert h.batch['approved_count'] == h.batch['spent'] == 1
    h.assert_post(f'{base_url}/images/edits?async=true', soon=True)


@pytest.mark.parametrize('mode,path', [('openai', 'edits'), ('openai-json', 'generations')])
def test_729_lost_async_response_queries_durable_client_number(soon_edits_590, mode, path, caplog):
    h = soon_edits_590
    h.provider['image_request_mode'] = mode
    from app.services import soon_native_recovery
    h.monkeypatch.setattr(soon_native_recovery, 'POLL_INTERVAL_SECONDS', 0.01)
    caplog.set_level('INFO', logger='app.services.soon_native_recovery')
    before_send = []

    def lost_ack(request):
        h.calls.append((request.method, request.url))
        if request.method == 'POST':
            h.posts.append(request)
            with h.reopen() as reader:
                before_send.extend(item['provider_task']['slots']['0'] for node in reader.canvas(h.pid)['nodes']
                                   for item in node.get('pendingTasks', []))
            return httpx.Response(524, text='lost acknowledgement')
        reply = {'status': 'SUCCESS', 'task_id': _UPSTREAM_TASK,
                 'data': [{'b64_json': base64.b64encode(h.output).decode('ascii')}]}
        return httpx.Response(200, json={'code': 'success', 'data': reply} if path == 'edits' else reply)

    h.receive = lost_ack
    task = h.run('browser')
    post, = h.posts
    assert post.url == httpx.URL(f'{_SOON}/images/{path}?async=true')
    h.assert_archived(task)
    client_id = post.headers['x-studio-task-id']
    assert re.fullmatch('ff-[0-9a-f]{32}', client_id)
    assert [slot['task_id'] for slot in before_send] == [client_id]
    assert post.extensions['timeout'] == dict(connect=20, read=generation.AI_REQUEST_TIMEOUT, write=120, pool=20)
    assert h.calls == [('POST', post.url), ('GET', httpx.URL(f'{_SOON}/images/tasks/{client_id}'))]
    with h.reopen() as reader:
        output, = h.history_entry(reader)['outputs']
        assert (output['client_task_id'], output['upstream_task_id']) == (client_id, _UPSTREAM_TASK)
    assert any(all(value in line for value in (client_id, _UPSTREAM_TASK, h.task_id)) for line in caplog.messages)


def test_590_soon_edits_browser_restart_only_queries_the_accepted_task(soon_edits_590):
    h = soon_edits_590
    h.result_shape = 'nested'
    h.interrupt = True
    h.submit_browser()
    h.forget_browser_worker()
    post, = h.posts
    poll = ('GET', httpx.URL(f'https://api.soonstudio.ai{_POLL_PATH}'))
    assert h.calls == [('POST', post.url), poll]
    h.assert_receipt('browser')
    h.store.close()
    h.store = ProjectStore(h.store.root, snapshot_delay=0)
    h.monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', h.store)
    h.read_browser_task(recover=True)
    h.assert_archived(h.wait_browser())
    assert h.calls == [('POST', post.url), poll, poll, ('GET', httpx.URL(f'https://{_ASSET_IP}{_ASSET_PATH}'))]
    h.assert_post(f'{_SOON}/images/edits?async=true', soon=True)


@pytest.mark.parametrize('entry', ['browser', 'agent'])
def test_590_soon_edits_still_accept_direct_images(soon_edits_590, entry):
    h = soon_edits_590
    task = h.run(entry)
    post, = h.posts
    assert h.calls == [('POST', post.url)]
    h.assert_archived(task)
    h.assert_post(f'{_SOON}/images/edits?async=true', soon=True)


@pytest.mark.parametrize('edit_url', [
    pytest.param('https://other-590.invalid/v1/images/edits?fixture=1', id='different-host-and-existing-query'),
    pytest.param('https://api.soonstudio.ai.lookalike.invalid/v1/images/edits', id='lookalike-host'),
    pytest.param('https://api.soonstudio.ai:444/v1/images/edits', id='nonstandard-port'),
    pytest.param('http://api.soonstudio.ai:443/v1/images/edits', id='not-https'),
    pytest.param('https://api.soonstudio.ai/v1/images/alternate-edits', id='other-path'),
])
def test_590_other_edit_endpoints_keep_the_legacy_multipart_contract(soon_edits_590, edit_url):
    h = soon_edits_590
    h.provider['image_edit_endpoint'] = edit_url
    task = h.run('browser')
    post = h.assert_post(edit_url, soon=False)
    assert h.calls == [('POST', post.url)]
    fields, files = _multipart_590(post)
    assert fields == {'model': _MODEL, 'prompt': _PROMPT, 'aspect_ratio': '1:1', 'resolution': '1k', 'quality': 'high'}
    assert files == [('image', h.reference['filename'], 'image/png', h.reference_bytes)]
    h.assert_archived(task)


@pytest.mark.parametrize('entry', ['browser', 'agent'])
@pytest.mark.parametrize('failure', ['connect', 'reset'])
def test_590_soon_edits_disconnect_before_response_never_reposts(soon_edits_590, entry, failure):
    h = soon_edits_590
    h.transport_failure = failure
    task = h.run(entry)
    post, = h.posts
    assert h.calls == [('POST', post.url)]
    assert task['status'] == 'failed', task
    assert not task.get('upstream_task_id')
    if entry == 'agent':
        row, = h.batch['items']
        assert row['attempts'] == h.batch['spent'] == 1
        assert task['failure']['code'] == 'TRANSIENT'
        with h.reopen() as reader:
            history = h.history_entry(reader)
            assert history['failure']['code'] == 'TRANSIENT'
            assert history['replay_safe'] is history['automatic_retry'] is False
    else:
        assert ('请求没有发出，未扣费' if failure == 'connect' else '已停止自动重发') in task['error']
        assert not task.get('can_recover')
