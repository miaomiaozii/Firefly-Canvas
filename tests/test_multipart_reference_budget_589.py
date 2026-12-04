"""#589: real browser and Agent multipart entry points with an in-memory provider."""
import base64
from contextlib import asynccontextmanager
from dataclasses import dataclass
from email.message import Message
from email.parser import BytesParser
import hashlib
import io
from pathlib import Path
from queue import Queue
import random
import socket
import time

import httpx
from fastapi.testclient import TestClient
from PIL import Image
import pytest

import main
from app.project_sessions import register_project_session, unregister_project_session
from app.routers import api_agent_tools
from app.services import agent_host, generation, image_transport
from app.services.agent_host import AgentSession, agent_host_manager
from firefly_projects import ProjectStore
from tests.test_agent_batch_400 import status_until
from tests.test_agent_generation_failures_401 import start_batch

SOON_HARD = 26_214_400
SOON_TARGET = 25_000_000
UNKNOWN_LIMIT = 12_000_000


@pytest.fixture(autouse=True)
def block_outbound_589(monkeypatch):
    def refuse(*_args, **_kwargs):
        raise AssertionError('live network is forbidden in #589 tests')

    real_connect, real_socketpair = socket.socket.connect, socket.socketpair

    def self_pipe(*args, **kwargs):
        # Windows asyncio needs a stdlib loopback socketpair even for ASGI/MockTransport.
        with monkeypatch.context() as local:
            local.setattr(socket.socket, 'connect', real_connect)
            return real_socketpair(*args, **kwargs)

    monkeypatch.setattr(socket, 'socketpair', self_pipe)
    monkeypatch.setattr(socket.socket, 'connect', refuse)
    monkeypatch.setattr(socket.socket, 'connect_ex', refuse)
    monkeypatch.setattr(socket, 'getaddrinfo', refuse)


def synthetic_png_589(size, *, noise_rows=0):
    image = Image.new('RGBA', (size, size), (13, 44, 88, 177))
    if noise_rows:
        pixels = random.Random(589).randbytes(size * noise_rows * 4)
        image.paste(Image.frombytes('RGBA', (size, noise_rows), pixels))
    stream = io.BytesIO()
    image.save(stream, 'PNG')
    return stream.getvalue()


@pytest.fixture(scope='module')
def over_soon_cap():
    # Fill only enough rows to cross the cap; keep 4096x4096 RGBA without 64 MB wire bodies.
    data = synthetic_png_589(4096, noise_rows=1680)
    assert len(data) > SOON_HARD
    return data


@pytest.fixture(scope='module')
def over_unknown_cap():
    data = synthetic_png_589(2048, noise_rows=2048)
    assert len(data) > UNKNOWN_LIMIT
    return data


@dataclass(frozen=True)
class FilePart:
    digest: str
    size: int

    @classmethod
    def of(cls, content):
        return cls(hashlib.sha256(content).hexdigest(), len(content))


@dataclass(frozen=True)
class Post:
    images: tuple[FilePart, ...]
    status: int


def multipart_images(request):
    headers = Message()
    headers['Content-Type'] = request.headers['content-type']
    assert headers.get_content_type() == 'multipart/form-data'
    boundary = headers.get_boundary().encode('ascii')
    start, *parts, end = request.content.split(b'--' + boundary)
    assert start == b'' and end == b'--\r\n'
    images, fields = [], {}
    for part in parts:
        head, sep, content = part.partition(b'\r\n\r\n')
        assert sep and content.endswith(b'\r\n')
        name = BytesParser().parsebytes(head[2:], headersonly=True).get_param('name', header='Content-Disposition')
        if name == 'image':
            images.append(FilePart.of(content[:-2]))
        else:
            assert name not in fields
            fields[name] = content[:-2]
    assert fields['model'] == b'synthetic-589'
    assert fields.get('n', b'1') == b'1'
    return tuple(images)


class Harness:
    def __init__(self, client, store, pid):
        self.client, self.store, self.pid = client, store, pid
        self.endpoint = f'/api/project-library/{pid}'
        self.events = Queue()
        self.posts = []
        self.rejected_body_bytes = []

    def run(self, entry, references, *, n, base_url, cap, rejection, acceptance=None):
        self.base_url, self.cap, self.rejection = base_url, cap, rejection
        self.acceptance = acceptance or {}
        self.originals = [self.store.import_media(self.pid, data, f'ref-{i}.png', 'image/png')
                          for i, data in enumerate(references)]
        self.asset_ids = [record['asset_id'] for record in self.originals]
        nodes = [
            {'id': 'actor', 'type': 'smart-agent'},
            {'id': 'source', 'type': 'smart-image', 'images': [{'asset_id': aid} for aid in self.asset_ids]},
            {'id': 'result', 'type': 'smart-image', 'prompt': 'Draw a synthetic test image', 'runSettings': {
                'routingMode': 'manual', 'provider_id': 'offline-589', 'model': 'synthetic-589', 'count': n,
                'ratio': 'square',
            }},
        ]
        edges = [{'id': f'ref-{i}', 'kind': 'input', 'agentRef': True, 'from': 'source', 'to': 'result',
                  'order': i + 1, 'role': 'product' if i == 0 else 'detail', 'enabled': True, 'asset_id': aid}
                 for i, aid in enumerate(self.asset_ids)]
        canvas = self.store.apply_mutations(self.pid, [{'op': 'upsert_node', 'node': node} for node in nodes] +
                                            [{'op': 'upsert_edge', 'edge': edge} for edge in edges], base_revision=0)
        if entry == 'agent':
            batch = start_batch(self, ('result',))
            final = status_until(self, batch, lambda data: data['status'] in {'done', 'paused'}, timeout=45)
            row, = final['items']
            self.task_id = row['task_id']
            response = self.client.get(f'/api/projects/{self.pid}/generate/tasks/{self.task_id}',
                                       headers={'X-Agent-Project': self.pid})
            assert response.status_code == 200, response.text
            return response.json()
        response = self.client.post(self.endpoint + '/image-generation-tasks', json={
            'prompt': nodes[-1]['prompt'], 'routing_mode': 'manual', 'provider_id': 'offline-589',
            'model': 'synthetic-589', 'reference_asset_ids': self.asset_ids, 'result_node_id': 'result',
            'base_revision': canvas['revision'], 'n': n,
        })
        assert response.status_code == 202, response.text
        self.task_id = response.json()['task_id']
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            reply = self.client.get(f'/api/canvas-image-tasks/{self.task_id}')
            assert reply.status_code == 200, reply.text
            task = reply.json()
            if task['status'] in {'succeeded', 'failed', 'timeout', 'cancelled'}:
                return task
            time.sleep(0.02)
        pytest.fail('browser image task did not settle')

    def receive(self, request):
        assert request.method == 'POST'
        expected_url = httpx.URL(f'{self.base_url}/images/edits')
        allowed_urls = {expected_url}
        # #590 owns the Soon async wire contract; this stub checks the upload budget in either mode.
        if expected_url == httpx.URL('https://api.soonstudio.ai/v1/images/edits'):
            allowed_urls.add(expected_url.copy_set_param('async', 'true'))
        assert request.url in allowed_urls
        assert request.headers['authorization'] == 'Bearer synthetic-589'
        body_bytes = int(request.headers['content-length'])
        assert body_bytes == len(request.content)
        images = multipart_images(request)
        assert len(images) == len(self.asset_ids)
        rejected = self.cap is None or any(part.size > self.cap for part in images)
        status, error = self.rejection if rejected else (200, None)
        self.posts.append(Post(images, status))
        if rejected:
            self.rejected_body_bytes.append(body_bytes)
            return httpx.Response(status, json={'error': error, **self.acceptance})
        output = base64.b64encode(synthetic_png_589(8 + len(self.posts))).decode('ascii')
        return httpx.Response(200, json={'data': [{'b64_json': output}]})

    def durable_history(self, references):
        self.store.flush(self.pid)
        reopened = ProjectStore(self.store.root, snapshot_delay=0)
        try:
            history, = [record for record in reopened.canvas(self.pid)['history']
                        if record.get('task_id') == self.task_id]
            for original, raw in zip(self.originals, references, strict=True):
                record = reopened.media_record(self.pid, original['asset_id'])
                assert record['filename'] == original['filename']
                assert FilePart.of(Path(record['path']).read_bytes()) == FilePart.of(raw)
            return history
        finally:
            reopened.close()


@pytest.fixture(name='wire')
def multipart_wire_589(tmp_path, monkeypatch):
    @asynccontextmanager
    async def offline_lifespan(_app):
        # Keep the ASGI event loop across Agent confirmation requests without starting runtime services.
        yield

    monkeypatch.setattr(main.app.router, 'lifespan_context', offline_lifespan)
    store = ProjectStore(tmp_path / '589-projects', snapshot_delay=0)
    pid = store.create_project('Offline #589')['id']
    monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', store)
    # Collection can load main.py under an alias; confirmations must journal in this fixture's Store.
    monkeypatch.setattr(agent_host, '_app_main', main)
    monkeypatch.setattr(main, 'api_headers', lambda **_: {'Authorization': 'Bearer synthetic-589'})
    monkeypatch.setattr(generation, 'load_upstream_direct', lambda: False)
    with TestClient(main.app, base_url='http://localhost', headers={'Origin': 'http://localhost'}) as client:
        harness = Harness(client, store, pid)

        def providers(**_kwargs):
            return [{
                'id': 'offline-589', 'name': 'Offline #589', 'base_url': harness.base_url, 'enabled': True,
                'primary': True, 'protocol': 'openai', 'image_request_mode': 'openai',
                'image_models': ['synthetic-589'], 'image_model_capabilities': {
                    'synthetic-589': {'arbitrary_size': True, 'resolutions': ['1k'], 'aspect_ratios': ['1:1']},
                },
            }]

        def transport(provider, **options):
            return image_transport.create_image_transport_client(
                provider, transport=httpx.MockTransport(harness.receive), trust_env=False, **options)

        monkeypatch.setattr(main, 'load_api_providers', providers)
        monkeypatch.setattr(generation, '_create_image_transport_client', transport)
        tab = object()
        register_project_session(tab, pid)
        session = AgentSession(project_id=pid, node_id='actor', autonomy='standard')
        session._current_turn_id = 'offline-589-turn'

        async def observe(_session, event):
            harness.events.put(event)

        session.event_handlers.append(observe)
        monkeypatch.setitem(agent_host_manager.sessions, f'{pid}:actor', session)
        try:
            yield harness
        finally:
            unregister_project_session(tab)
            api_agent_tools.reset_generation_counts(pid)
            store.close()


def assert_reports(history, accepted, *, rejected_body_bytes=()):
    assert history['status'] == 'succeeded'
    assert len(history['outputs']) == len(accepted) == 2
    reports = history['reference_preparation']
    assert len(reports) == len(accepted)
    assert history['reference_note']
    for report, post in zip(reports, accepted, strict=True):
        assert report['rejected_body_bytes'] == list(rejected_body_bytes)
        assert report['changed'] is True
        rows = report['reference_rows']
        assert [row['byte_count'] for row in rows] == [image.size for image in post.images]
        assert [row['changed'] for row in rows] == [False, True]


@pytest.mark.parametrize('entry,base_url', [
    ('browser', 'https://api.soonstudio.ai/v1'),
    ('agent', 'https://api.soonstudio.ai:443/v1'),
], ids=['browser-default-443', 'agent-explicit-443'])
def test_known_soon_prepares_large_file_before_any_post(wire, over_soon_cap, entry, base_url):
    refs = [synthetic_png_589(64), over_soon_cap]
    originals = tuple(map(FilePart.of, refs))
    task = wire.run(entry, refs, n=2, base_url=base_url, cap=SOON_HARD,
                    rejection=(413, {'message': 'stub per-file limit'}))
    assert len(wire.posts) == 2, task.get('error')
    assert all(post.images[1].size <= SOON_TARGET for post in wire.posts), wire.posts
    assert all(post.status == 200 and post.images[0] == originals[0] for post in wire.posts)
    assert task['status'] == 'succeeded', task.get('error')
    assert_reports(wire.durable_history(refs), wire.posts)


def test_known_soon_limit_is_per_file_not_the_multipart_total(wire, over_unknown_cap):
    refs = [over_unknown_cap, synthetic_png_589(2048, noise_rows=1792)]
    originals = tuple(map(FilePart.of, refs))
    assert sum(part.size for part in originals) > SOON_HARD > SOON_TARGET > max(part.size for part in originals)
    task = wire.run('browser', refs, n=1, base_url='https://api.soonstudio.ai/v1', cap=SOON_HARD,
                    rejection=(413, {'message': 'stub per-file limit'}))
    assert wire.posts == [Post(originals, 200)]
    assert task['status'] == 'succeeded', task.get('error')
    assert len(wire.durable_history(refs)['outputs']) == 1


def test_nonstandard_soon_port_does_not_get_the_known_limit(wire, over_soon_cap):
    refs = [over_soon_cap]
    task = wire.run('browser', refs, n=1, base_url='https://api.soonstudio.ai:444/v1', cap=len(refs[0]),
                    rejection=(413, {'message': 'stub per-file limit'}))
    assert wire.posts == [Post(tuple(map(FilePart.of, refs)), 200)]
    assert task['status'] == 'succeeded', task.get('error')


SIZE_ERRORS = [
    pytest.param((413, {'message': 'stub per-file limit'}), id='http-413'),
    pytest.param((400, {'type': 'payload_too_large', 'message': 'stub rejected'}), id='http-400-type'),
    pytest.param((400, {'code': 'LIMIT_FILE_SIZE', 'message': 'stub rejected'}), id='http-400-code'),
]


@pytest.mark.parametrize('entry', ['browser', 'agent'])
@pytest.mark.parametrize('size_error', SIZE_ERRORS)
def test_unknown_limit_shrinks_largest_and_shares_trial(wire, over_unknown_cap, entry, size_error):
    refs = [synthetic_png_589(64), over_unknown_cap]
    originals = tuple(map(FilePart.of, refs))
    task = wire.run(entry, refs, n=2, base_url='https://offline-589.invalid/v1', cap=UNKNOWN_LIMIT,
                    rejection=size_error)
    assert wire.posts and wire.posts[0] == Post(originals, size_error[0]), task.get('error')
    assert 3 <= len(wire.posts) <= 6
    assert all(post.images[0] == originals[0] for post in wire.posts)
    assert all(post.images[1].size < originals[1].size for post in wire.posts[1:]), wire.posts
    rejected = [post.images for post in wire.posts if post.status != 200]
    assert len(rejected) == len(set(rejected)), 'siblings must not repeat rejected multipart variants'
    accepted = [post for post in wire.posts if post.status == 200]
    assert len(accepted) == 2 and accepted[0].images == accepted[1].images
    assert task['status'] == 'succeeded', task.get('error')
    assert_reports(wire.durable_history(refs), accepted, rejected_body_bytes=wire.rejected_body_bytes)


@pytest.mark.parametrize('entry', ['browser', 'agent'])
@pytest.mark.parametrize('size_rejection', [True, False], ids=['exhausted-size', 'ordinary-400'])
def test_definite_rejection_settles_without_unknown_submission(wire, over_unknown_cap, entry, size_rejection):
    refs = [synthetic_png_589(64), over_unknown_cap]
    originals = tuple(map(FilePart.of, refs))
    rejection = (413, {'message': 'stub rejects every size'}) if size_rejection else (
        400, {'code': 'invalid_request_error', 'message': 'unsupported aspect ratio'})
    task = wire.run(entry, refs, n=2 if size_rejection else 1, base_url='https://offline-589.invalid/v1',
                    cap=None, rejection=rejection)
    assert wire.posts and wire.posts[0] == Post(originals, rejection[0]), task.get('error')
    if size_rejection:
        assert 2 <= len(wire.posts) <= 5
        assert all(post.status == 413 and post.images[0] == originals[0] for post in wire.posts)
        assert wire.posts[-1].images[1].size < originals[1].size
    else:
        assert len(wire.posts) == 1
    assert task['status'] == 'failed', task.get('error')
    assert not task.get('submission_unknown') and not task.get('can_recover')
    history = wire.durable_history(refs)
    assert history['status'] == 'failed' and not history['outputs']
    assert not history.get('submission_unknown')
    if size_rejection:
        for message in (task['error'], history['error']):
            assert all(text in message for text in ('参考图太大', '未扣费', '请换小一点的参考图', rejection[1]['message']))
        assert history['reference_preparation']
        assert all(report['rejected_body_bytes'] == wire.rejected_body_bytes
                   for report in history['reference_preparation'])
        if entry == 'agent':
            assert history['failure']['code'] == 'REFERENCE_TOO_LARGE'
            assert history['replay_safe'] is False and history['automatic_retry'] is False
    elif entry == 'agent':
        assert history['failure']['code'] == 'INVALID_PARAMS'
        assert '服务商不支持生成参数' in task['error'] and '服务商不支持生成参数' in history['error']
    else:
        assert rejection[1]['message'] in task['error'] and rejection[1]['message'] in history['error']


@pytest.mark.parametrize('entry', ['browser', 'agent'])
@pytest.mark.parametrize('evidence', ['task-id', 'image'])
def test_413_with_acceptance_evidence_does_not_resubmit(wire, over_unknown_cap, entry, evidence):
    refs = [over_unknown_cap]
    acceptance = ({'task_id': 'offline-task-589'} if evidence == 'task-id' else
                  {'data': [{'b64_json': base64.b64encode(synthetic_png_589(8)).decode('ascii')}]})
    task = wire.run(entry, refs, n=1, base_url='https://offline-589.invalid/v1', cap=None,
                    rejection=(413, {'message': 'stub reports size error'}), acceptance=acceptance)
    assert wire.posts == [Post(tuple(map(FilePart.of, refs)), 413)], task.get('error')
    assert task['status'] == 'failed' and task.get('submission_unknown') is True
    assert wire.durable_history(refs)['submission_unknown'] is True
