"""#641: Browser batch settlement through ASGI and a real loopback image provider."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from http.server import BaseHTTPRequestHandler
import io
import json
from pathlib import Path
import socket
from threading import Lock, Thread
from types import SimpleNamespace

from fastapi.testclient import TestClient
import httpcore
from PIL import Image
import pytest

from tests.quiet_server import QuietThreadingHTTPServer


ORIGIN = 'http://127.0.0.1'
PROVIDER_ID = 'fixture-641'
MODEL = 'fixture-square-641'
API_KEY = 'fixture-only-key-641'
NODE = 'browser-result-641'
PROMPT = 'Draw the offline 641 fixture'
SUBMIT_PATH = '/v1/images/generations'
INVALID_SIZE = 'Invalid image size: use a supported size'
REPLIES = {
    'invalid_params': (400, {'error': {'code': 'invalid_size', 'message': INVALID_SIZE}}),
    'ambiguous_502': (502, {'error': {'message': 'Bad gateway'}}),
}


def image_path(number):
    return f'/fixture/{number}.png'


def upstream_id(number):
    return f'upstream-provider-641-{number}'


def _browser641_png(number):
    buffer = io.BytesIO()
    Image.new('RGB', (7, 5), (number, 90, 180)).save(buffer, format='PNG')
    return buffer.getvalue()


class ImageOriginHandler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        if self.path != SUBMIT_PATH:
            self.server.unexpected.append(('POST', self.path))
            self.send_error(404)
            return
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        with self.server.requests_lock:
            self.server.posts.append((self.headers.get('Authorization'), body))
            number = len(self.server.posts)
            rejection = self.server.first_reply if number == 1 else None
            if rejection is None:
                self.server.paid[image_path(number)] = number
        if rejection is None:
            status, reply = 200, {
                'task_id': upstream_id(number),
                'data': [{'url': self.server.base + image_path(number)}],
            }
        else:
            status, reply = rejection
        self.send_bytes('application/json', json.dumps(reply).encode('utf-8'), status=status)

    def do_GET(self):
        self.server.gets.append(self.path)
        with self.server.requests_lock:
            number = self.server.paid.get(self.path)
        if number is None:
            self.send_error(404)
            return
        # Observe the actual sidecar at the network boundary, before returning bytes to the downloader.
        self.server.checkpoints[number] = [
            json.loads(path.read_text(encoding='utf-8'))
            for path in self.server.queue_dir.glob('generation-*.json')
        ]
        self.send_bytes('image/png', _browser641_png(number))

    def send_bytes(self, content_type, body, *, status=200):
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def browser_batch(request, tmp_path, monkeypatch):
    import main
    from app import core
    from app.routers import api_project_library as router
    from app.services import generation
    from firefly_projects import ProjectStore

    tasks = {}
    for module in (main, core, router):
        monkeypatch.setattr(module, 'CANVAS_TASKS', tasks)
    for module in (core, router):
        monkeypatch.setattr(module, 'PROJECT_IMAGE_GENERATION_FUTURES', {})
        monkeypatch.setattr(module, 'PROJECT_IMAGE_GENERATION_ORPHANS', {})
    monkeypatch.setattr(main, 'GLOBAL_LOOP', None)
    monkeypatch.setattr(generation, 'load_upstream_direct', lambda: True)
    with (
        QuietThreadingHTTPServer(('127.0.0.1', 0), ImageOriginHandler) as origin,
        socket.socket() as refused,
        closing(ProjectStore(tmp_path / 'projects', snapshot_delay=0)) as store,
        closing(TestClient(main.app, base_url=ORIGIN, headers={'Origin': ORIGIN})) as client,
        ThreadPoolExecutor(max_workers=1) as worker,
    ):
        origin.base = f'{ORIGIN}:{origin.server_port}'
        origin.posts, origin.gets, origin.unexpected = [], [], []
        origin.checkpoints, origin.paid = {}, {}
        origin.case = request.param
        origin.first_reply = None if origin.case == 'not_sent' else REPLIES[origin.case]
        origin.requests_lock = Lock()
        refused.bind(('127.0.0.1', 0))
        refused_port = refused.getsockname()[1]
        assert 3000 not in (origin.server_port, refused_port)
        providers = [{
            'id': PROVIDER_ID, 'name': 'Fixture 641', 'enabled': True, 'protocol': 'openai',
            'base_url': origin.base + '/v1', 'image_models': [MODEL],
            'image_model_capabilities': {MODEL: {
                'sizes': ['1024x1024'], 'media_types': ['image'], 'aspect_ratios': ['1:1'],
                'resolutions': ['1k'], 'max_reference_images': 0,
            }},
        }]
        monkeypatch.setattr(main, 'load_api_providers', lambda: providers)
        monkeypatch.setattr(main, 'provider_env_key_value', lambda _provider: API_KEY)
        monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', store)
        monkeypatch.setattr(core, 'PROJECT_IMAGE_GENERATION_EXECUTOR', worker)

        async def resolve_fixture_image(url, *_args, **_kwargs):
            # The production result downloader rejects private URLs; permit only this fixture's paid URLs.
            with origin.requests_lock:
                assert url in {origin.base + path for path in origin.paid}, url
            return url, {}, {}

        monkeypatch.setattr(core, 'ensure_public_generation_target', resolve_fixture_image)
        connect_tcp = httpcore.AnyIOBackend.connect_tcp
        failed_connects, connection_targets = [], []
        first_submitter = None

        async def connect(backend, host, port, *args, **kwargs):
            nonlocal first_submitter
            connection_targets.append((host, port))
            assert (host, port) == ('127.0.0.1', origin.server_port)
            candidate = asyncio.current_task()
            if origin.first_reply is not None:
                return await connect_tcp(backend, host, port, *args, **kwargs)
            if first_submitter is None:
                first_submitter = candidate
            if candidate is not first_submitter:
                return await connect_tcp(backend, host, port, *args, **kwargs)
            # A bound, non-listening port fails in the real TCP stack before any POST bytes can leave.
            try:
                await connect_tcp(backend, host, refused_port, *args, **kwargs)
            except httpcore.ConnectError as exc:
                failed_connects.append(exc)
                raise
            raise AssertionError('the non-listening loopback port unexpectedly accepted a connection')

        monkeypatch.setattr(httpcore.AnyIOBackend, 'connect_tcp', connect)
        project_id = store.create_project('Offline Browser partial 641')['id']
        origin.queue_dir = store.root / project_id / 'private-result-downloads'
        store.apply_mutations(project_id, [{'op': 'upsert_node', 'node': {
            'id': NODE, 'type': 'smart-image', 'images': [],
        }}], base_revision=0)
        thread = Thread(target=origin.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
        thread.start()
        try:
            yield SimpleNamespace(client=client, store=store, origin=origin, project_id=project_id,
                                  project_url=f'/api/project-library/{project_id}',
                                  endpoint=f'/api/project-library/{project_id}/image-generation-tasks',
                                  worker=worker, tasks=tasks, failed_connects=failed_connects,
                                  connection_targets=connection_targets)
        finally:
            worker.shutdown(wait=True)
            origin.shutdown()
            thread.join(timeout=3)


def finished(batch, task_id):
    # All production generation futures run on the fixture's single worker, including the retry.
    batch.worker.submit(lambda: None).result(timeout=20)
    response = batch.client.get(f'{batch.endpoint}/{task_id}?recover=0')
    assert response.status_code == 200, response.text
    return response.json()


def project_canvas(batch):
    response = batch.client.get(batch.project_url)
    assert response.status_code == 200, response.text
    return response.json()['canvas']


def _browser641_task_record(canvas, task_id):
    record, = [row for row in canvas['history'] if row.get('task_id') == task_id]
    return record


def settled_node(canvas):
    node, = [node for node in canvas['nodes'] if node['id'] == NODE]
    assert not node.get('pendingTasks') and not node.get('pending')
    return node


def media_bytes(batch, item):
    response = batch.client.get(f"{batch.project_url}/media/{item['asset_id']}")
    assert response.status_code == 200, response.text
    return response.content


def _browser641_start_batch(batch):
    started = batch.client.post(batch.endpoint, json={
        'prompt': PROMPT, 'routing_mode': 'manual', 'provider_id': PROVIDER_ID, 'model': MODEL,
        'result_node_id': NODE, 'idempotency_key': 'browser:641:offline', 'base_revision': 1, 'n': 2,
    })
    assert started.status_code == 202, started.text
    return started.json()['task_id']


def assert_traffic(batch, post_count, downloads):
    assert not batch.origin.unexpected
    assert len(batch.origin.posts) == post_count, batch.origin.posts
    for auth, sent in batch.origin.posts:
        assert auth == f'Bearer {API_KEY}'
        assert (sent['model'], sent['prompt'], sent['n']) == (MODEL, PROMPT, 1)
    assert batch.origin.gets == [image_path(number) for number in downloads]


def paid_checkpoint(batch, task_id, paid_number):
    checkpoint, = batch.origin.checkpoints[paid_number]
    item, = checkpoint['items']
    assert checkpoint['task_id'] == task_id
    assert checkpoint['upstream_task_id'] == item['upstream_task_id'] == upstream_id(paid_number)
    assert len({task_id, checkpoint['history_id'], upstream_id(paid_number)}) == 3
    assert item['candidate_index'] in {0, 1}
    return checkpoint, item


@contextmanager
def cold_store(batch, monkeypatch):
    import main
    from firefly_projects import ProjectStore

    batch.store.flush(batch.project_id)
    with main.CANVAS_TASK_LOCK:
        batch.tasks.clear()
    with closing(ProjectStore(batch.store.root, snapshot_delay=0)) as reopened, monkeypatch.context() as patch:
        patch.setattr(main, 'FIREFLY_PROJECT_STORE', reopened)
        yield


@pytest.mark.parametrize('browser_batch', ['not_sent', 'invalid_params'], indirect=True)
def test_browser_batch_retries_only_the_known_missing_candidate(browser_batch, monkeypatch):
    batch = browser_batch
    unsent = batch.origin.case == 'not_sent'
    paid_number = 1 if unsent else 2
    task_id = _browser641_start_batch(batch)
    terminal = finished(batch, task_id)
    assert bool(batch.failed_connects) is unsent, (batch.connection_targets, terminal)
    assert_traffic(batch, paid_number, [paid_number])

    record = terminal['result']['history_record']
    assert record.get('partial_generation') is True, (
        'BROWSER_PARTIAL_COMPLETION_641' if unsent else 'BROWSER_INVALID_PARAMS_PARTIAL_641'
    )

    checkpoint, checkpoint_item = paid_checkpoint(batch, task_id, paid_number)
    history_id = record['id']
    original_output, = record['outputs']
    original_output_id = original_output['output_id']
    success_index = checkpoint_item['candidate_index']
    assert checkpoint['history_id'] == history_id and checkpoint_item['output_id'] == original_output_id
    if unsent:
        assert success_index == 1
    assert not Path(batch.store.image_result_download_queue_path(batch.project_id, history_id)).exists()

    def assert_partial(snapshot):
        history = snapshot['result']['history_record']
        assert snapshot['status'] == history['status'] == 'partial_failed'
        assert history['id'] == history_id and history['retry_missing_count'] == 1
        assert (history['download']['history_id'], history['download']['status']) == (history_id, 'succeeded')
        assert not snapshot.get('submission_unknown') and not snapshot['can_recover']
        assert snapshot['result']['history_recorded'] is True
        assert [item['output_id'] for item in snapshot['result']['image_items']] == [original_output_id]
        assert [item['output_id'] for item in snapshot['result']['final_node']['images']] == [original_output_id]
        outcomes = history['candidate_outcomes']
        assert [row['candidate_index'] for row in outcomes] == [0, 1]
        missing, succeeded = outcomes[1 - success_index], outcomes[success_index]
        assert (missing['status'], missing['possible_charge'], missing['output_ids']) == (
            'not_sent' if unsent else 'failed', False, [],
        )
        assert missing['reason'] and not missing.get('upstream_task_id')
        if not unsent:
            assert 'HTTP 400' in missing['reason'] and INVALID_SIZE in missing['reason'], missing
        assert (succeeded['status'], succeeded['output_ids']) == ('succeeded', [original_output_id])
        if succeeded.get('upstream_task_id'):
            assert succeeded['upstream_task_id'] == upstream_id(paid_number)

    assert_partial(terminal)
    with cold_store(batch, monkeypatch):
        assert_partial(finished(batch, task_id))
        canvas = project_canvas(batch)
        assert _browser641_task_record(canvas, task_id)['id'] == history_id
        assert [item['output_id'] for item in settled_node(canvas)['images']] == [original_output_id]
        assert media_bytes(batch, original_output) == _browser641_png(paid_number)

        queue_url = f'{batch.project_url}/image-result-downloads'
        queue_list = batch.client.get(queue_url)
        assert queue_list.status_code == 200, queue_list.text
        assert queue_list.json()['groups'] == []
        completed = batch.client.get(f'{queue_url}/{history_id}')
        assert completed.status_code == 200, completed.text
        download = completed.json()
        assert (download['history_id'], download['status'], download['downloaded'], download['total']) == (
            history_id, 'succeeded', 1, 1,
        )
        item, = download['items']
        assert (item['output_id'], item['status'], item['can_retrieve']) == (original_output_id, 'succeeded', False)

        retry = batch.client.post(f'{batch.endpoint}/{task_id}/retry')
        assert retry.status_code == 202, retry.text
        retry_id = retry.json()['task_id']
        assert retry_id != task_id and retry.json()['retry_of_task_id'] == task_id
        retried = finished(batch, retry_id)
        assert retried['status'] == 'succeeded'
        canvas = project_canvas(batch)
        original_record = _browser641_task_record(canvas, task_id)
        retry_record = _browser641_task_record(canvas, retry_id)
        assert original_record['id'] == history_id != retry_record['id']
        assert original_output_id in {item['output_id'] for item in original_record['outputs']}
        retry_output, = retry_record['outputs']
        assert retry_output['output_id'] != original_output_id
        images = settled_node(canvas)['images']
        ordered = [retry_output, original_output] if success_index == 1 else [original_output, retry_output]
        assert [item['output_id'] for item in images] == [item['output_id'] for item in ordered]
        assert [media_bytes(batch, item) for item in images] == [
            _browser641_png(paid_number if index == success_index else paid_number + 1) for index in range(2)
        ]

        replay = batch.client.post(f'{batch.endpoint}/{task_id}/retry')
        assert replay.status_code == 202, replay.text
        assert replay.json()['task_id'] == retry_id
        assert finished(batch, retry_id)['status'] == 'succeeded'

    assert_traffic(batch, paid_number + 1, [paid_number, paid_number + 1])
    assert batch.origin.posts[-1] == batch.origin.posts[0]
    assert not list(batch.origin.queue_dir.glob('generation-*.json'))


@pytest.mark.parametrize('browser_batch', ['ambiguous_502'], indirect=True)
def test_browser_batch_with_ambiguous_sibling_never_replays(browser_batch, monkeypatch):
    batch = browser_batch
    task_id = _browser641_start_batch(batch)
    terminal = finished(batch, task_id)
    assert not batch.failed_connects
    assert_traffic(batch, 2, [2])
    checkpoint, checkpoint_item = paid_checkpoint(batch, task_id, 2)
    paid_output, = terminal['result']['history_record']['outputs']
    paid_id = paid_output['output_id']
    assert checkpoint_item['output_id'] == paid_id
    assert media_bytes(batch, paid_output) == _browser641_png(2)

    def assert_uncertain(snapshot):
        history = snapshot['result']['history_record']
        assert snapshot.get('submission_unknown') is True and history.get('submission_unknown') is True, (
            'BROWSER_AMBIGUOUS_SIBLING_UNCERTAIN_641'
        )
        assert history['id'] == checkpoint['history_id'] and history['task_id'] == task_id
        assert not history.get('retry_missing_count')
        assert [item['output_id'] for item in history['outputs']] == [paid_id]
        canvas = project_canvas(batch)
        assert _browser641_task_record(canvas, task_id)['submission_unknown'] is True
        assert [item['output_id'] for item in settled_node(canvas)['images']] == [paid_id]

    def assert_blocked(suffix):
        response = batch.client.post(f'{batch.endpoint}/{task_id}/retry{suffix}')
        original = finished(batch, task_id)
        assert len(batch.origin.posts) == 2, ('BROWSER_AMBIGUOUS_SIBLING_NO_REPLAY_641', suffix)
        assert response.status_code == 409, response.text
        assert_uncertain(original)

    assert_uncertain(terminal)
    assert_blocked('')
    assert_blocked('?acknowledge_possible_charge=true')
    with cold_store(batch, monkeypatch):
        status = batch.client.get(f'{batch.endpoint}/{task_id}')
        assert status.status_code == 200, status.text
        assert_uncertain(status.json())
        assert_blocked('')
        assert_blocked('?acknowledge_possible_charge=true')
        assert not any(row.get('task_id') not in {None, '', task_id} for row in project_canvas(batch)['history'])
    assert_traffic(batch, 2, [2])
