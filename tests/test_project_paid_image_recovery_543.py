"""#543 public API with an offline image provider and real ProjectStore snapshots."""
import asyncio
import base64
import io
from threading import Event
import time

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image

import main
from app.routers import api_project_library
from app.routers.api_project_library import shutdown_project_generation_tasks
from app.services import generation, result_downloads
from firefly_projects import ProjectStore


PROVIDER_TASK = 'paid-stub-task-543'
PROVIDER = {
    'id': 'stub-paid-image', 'name': 'Paid image stub',
    'base_url': 'https://paid-images.invalid/v1', 'enabled': True,
    'protocol': 'openai', 'image_request_mode': 'openai-json',
    'image_models': ['stub-square'],
    'image_model_capabilities': {'stub-square': {
        'sizes': ['1024x1024'], 'aspect_ratios': ['1:1'], 'resolutions': ['1k'],
        'max_reference_images': 0,
    }},
}


def paid_stub_output():
    output = io.BytesIO()
    Image.new('RGB', (3, 2), 'red').save(output, format='PNG')
    return {'status': 'completed', 'data': [{'b64_json': base64.b64encode(output.getvalue()).decode()}]}


class PaidImageHarness:
    def __init__(self, tmp_path, monkeypatch):
        self.root = tmp_path / 'project-store'
        self.store = ProjectStore(self.root, snapshot_delay=0)
        self.monkeypatch = monkeypatch
        self.client = TestClient(main.app, base_url='http://127.0.0.1', headers={'origin': 'http://127.0.0.1'})
        self.project = self.store.create_project('Synthetic paid image')['id']
        self.store.apply_mutations(self.project, [{'op': 'upsert_node', 'node': {
            'id': 'result-node', 'type': 'smart-image', 'images': [],
        }}], base_revision=0)
        self.endpoint = f'/api/project-library/{self.project}'
        self.calls = []
        self.poll_responses = []
        self.interrupt_submit = False
        self.before_poll = None
        self.ids = []
        monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', self.store)
        monkeypatch.setattr(main, 'load_api_providers', lambda: [PROVIDER.copy()])
        monkeypatch.setattr(main, 'api_headers', lambda **_kwargs: {'Authorization': 'Bearer fixture-only'})
        monkeypatch.setattr(generation, 'IMAGE_POLL_INTERVAL', 0.01)
        monkeypatch.setattr(generation, '_create_image_transport_client', self.transport)

    def transport(self, *_args, **_kwargs):
        def serve(request):
            self.calls.append((request.method, str(request.url)))
            assert request.url.host == 'paid-images.invalid'
            if request.method == 'POST':
                assert request.url.path == '/v1/images/generations'
                if self.interrupt_submit:
                    raise asyncio.CancelledError
                return httpx.Response(200, json={'task_id': PROVIDER_TASK, 'status': 'queued'})
            assert request.method == 'GET'
            assert request.url.path == f'/v1/images/tasks/{PROVIDER_TASK}'
            if self.before_poll:
                self.before_poll()
            response = self.poll_responses.pop(0) if self.poll_responses else paid_stub_output()
            if isinstance(response, BaseException):
                raise response
            return response if isinstance(response, httpx.Response) else httpx.Response(200, json=response)
        return httpx.AsyncClient(transport=httpx.MockTransport(serve), trust_env=False)

    @property
    def posts(self):
        return sum(method == 'POST' for method, _ in self.calls)

    def submit(self, *, provider_id=PROVIDER['id'], count=1, base_revision=1):
        response = self.client.post(self.endpoint + '/image-generation-tasks', json={
            'prompt': 'synthetic image', 'routing_mode': 'auto', 'provider_id': provider_id,
            'size': '1024x1024', 'width': 1024, 'height': 1024, 'aspect_ratio': '1:1', 'resolution': '1k',
            'reference_asset_ids': [], 'media_type': 'image', 'result_node_id': 'result-node', 'base_revision': base_revision,
            'idempotency_key': 'fixture-543', 'n': count,
        })
        assert response.status_code == 202, response.text
        task_id = response.json()['task_id']
        self.ids.append(task_id)
        return task_id

    def task_url(self, task_id):
        return self.endpoint + f'/image-generation-tasks/{task_id}'

    def wait_terminal(self, task_id):
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            response = self.client.get(self.task_url(task_id) + '?recover=0')
            assert response.status_code == 200, response.text
            result = response.json()
            if result['status'] in {'succeeded', 'partial_failed', 'failed', 'timeout'}:
                return result
            time.sleep(0.02)
        pytest.fail(f'task did not settle: {result}')

    def restart(self, task_id):
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            with main.CANVAS_TASK_LOCK:
                if task_id not in main.PROJECT_IMAGE_GENERATION_FUTURES:
                    main.CANVAS_TASKS.pop(task_id, None)
                    break
            time.sleep(0.02)
        else:
            pytest.fail('interrupted worker still owns the task')
        self.store.close()
        self.store = ProjectStore(self.root, snapshot_delay=0)
        self.monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', self.store)

    def close(self):
        with main.CANVAS_TASK_LOCK:
            for task_id in self.ids:
                main.CANVAS_TASKS.pop(task_id, None)
        self.client.close()
        self.store.close()


@pytest.fixture
def paid_image_543(tmp_path, monkeypatch):
    harness = PaidImageHarness(tmp_path, monkeypatch)
    try:
        yield harness
    finally:
        assert harness.posts == 1, harness.calls
        harness.close()


@pytest.mark.parametrize('transient', ['500', '429', 'html'])
def test_543_provider_poll_glitch_does_not_resubmit(paid_image_543, transient):
    h = paid_image_543
    h.poll_responses = [{
        '500': httpx.Response(500), '429': httpx.Response(429, headers={'Retry-After': '0'}),
        'html': httpx.Response(200, text='<html>gateway</html>'),
    }[transient]]
    task = h.wait_terminal(h.submit())
    assert task['status'] == 'succeeded', task
    assert len(task['result']['image_items']) == 1
    assert [method for method, _ in h.calls] == ['POST', 'GET', 'GET']


def test_543_interrupted_poller_recovers_same_paid_task(paid_image_543):
    h = paid_image_543
    h.poll_responses = [asyncio.CancelledError()]
    task_id = h.submit()
    h.restart(task_id)
    assert h.calls == [('POST', 'https://paid-images.invalid/v1/images/generations'),
                      ('GET', 'https://paid-images.invalid/v1/images/tasks/' + PROVIDER_TASK)]
    opened = h.client.get(h.endpoint).json()
    node = next(n for n in opened['canvas']['nodes'] if n['id'] == 'result-node')
    assert node['pendingTasks'][0]['taskId'] == task_id
    task = h.wait_terminal(task_id)
    assert task['status'] == 'succeeded', task
    assert len(task['result']['image_items']) == 1
    assert [method for method, _ in h.calls] == ['POST', 'GET', 'GET']


def test_688_restarted_paid_image_history_keeps_original_start_and_duration(paid_image_543, monkeypatch):
    h = paid_image_543
    h.poll_responses = [asyncio.CancelledError()]
    earliest_submission = round(time.time() * 1000)
    task_id = h.submit()
    latest_submission = round(time.time() * 1000)
    h.restart(task_id)

    opened = h.client.get(h.endpoint)
    assert opened.status_code == 200, opened.text
    canvas = opened.json()['canvas']
    node = next(node for node in canvas['nodes'] if node['id'] == 'result-node')
    pending = next(task for task in node['pendingTasks'] if task['taskId'] == task_id)
    submitted_at = round(pending['createdAt'] * 1000)
    assert earliest_submission <= submitted_at <= latest_submission
    assert not any(record.get('task_id') == task_id for record in canvas['history'])
    assert [method for method, _ in h.calls] == ['POST', 'GET']

    clock = [submitted_at + 54_000]
    monkeypatch.setattr(main, 'now_ms', lambda: clock[0])

    def finish_after_restart():
        clock[0] = submitted_at + 118_500

    h.before_poll = finish_after_restart
    task = h.wait_terminal(task_id)
    assert task['status'] == 'succeeded', task
    assert [method for method, _ in h.calls] == ['POST', 'GET', 'GET']
    opened = h.client.get(h.endpoint)
    assert opened.status_code == 200, opened.text
    history, = (record for record in opened.json()['canvas']['history'] if record.get('task_id') == task_id)
    assert (history['created_at'], history['createdAt'], history['completed_at'], history['runMs']) == (
        submitted_at, submitted_at, submitted_at + 118_500, 118_500,
    )


def test_543_interrupted_submission_without_id_warns_and_never_resends(paid_image_543):
    h = paid_image_543
    h.interrupt_submit = True
    task_id = h.submit()
    h.restart(task_id)
    assert h.client.get(h.endpoint).status_code == 200
    task = h.client.get(h.task_url(task_id)).json()
    assert task['submission_unknown'] is True
    assert '可能已扣费' in task['error']
    unconfirmed = h.client.post(h.task_url(task_id) + '/retry')
    assert unconfirmed.status_code == 409, unconfirmed.text
    assert unconfirmed.json()['detail']['code'] == 'image_submission_unknown'
    assert [method for method, _ in h.calls] == ['POST']


def test_543_graceful_shutdown_keeps_accepted_task_recoverable(paid_image_543):
    h = paid_image_543
    polled, release = Event(), Event()

    def wait_for_shutdown():
        polled.set()
        assert release.wait(8)

    h.before_poll = wait_for_shutdown
    task_id = h.submit()
    try:
        assert polled.wait(6)
        asyncio.run(shutdown_project_generation_tasks())
    finally:
        release.set()
        h.before_poll = None
    h.restart(task_id)
    task = h.wait_terminal(task_id)
    assert task['status'] == 'succeeded', task
    assert len(task['result']['image_items']) == 1
    assert [method for method, _ in h.calls] == ['POST', 'GET', 'GET']


@pytest.mark.parametrize('change', ['key-changed', 'key-removed', 'provider-removed', 'provider-disabled'])
def test_543_restart_does_not_poll_without_original_binding(paid_image_543, change):
    h = paid_image_543
    h.poll_responses = [asyncio.CancelledError()]
    task_id = h.submit()
    h.restart(task_id)

    def changed_headers(**_kwargs):
        if change == 'key-removed':
            raise HTTPException(status_code=400, detail='未配置测试服务商的 API Key')
        return {'Authorization': 'Bearer different-account'}

    if change.startswith('key-'):
        h.monkeypatch.setattr(main, 'api_headers', changed_headers)
    else:
        providers = [] if change == 'provider-removed' else [{**PROVIDER, 'enabled': False}]
        h.monkeypatch.setattr(main, 'load_api_providers', lambda: providers)
    task = h.wait_terminal(task_id)
    assert task['submission_unknown'] is True
    assert '可能已扣费' in task['error']
    retry = h.client.post(h.task_url(task_id) + '/retry')
    assert retry.status_code == 409, retry.text
    assert retry.json()['detail']['code'] == 'image_submission_unknown'
    assert [method for method, _ in h.calls] == ['POST', 'GET']


def test_543_reachable_runninghub_receipt_is_not_an_orphan(paid_image_543):
    h = paid_image_543
    provider = {**PROVIDER, 'protocol': 'runninghub', 'id': 'custom-rh-543', 'wallet_api_key': 'fixture-only'}
    h.monkeypatch.setattr(main, 'load_api_providers', lambda: [provider.copy()])

    async def model_definition(_provider, model):
        assert model == 'stub-square'
        return {'endpoint': 'stub-square', 'params': []}

    h.monkeypatch.setattr(main, 'runninghub_model_definition', model_definition)

    def transport(*_args, **_kwargs):
        def serve(request):
            h.calls.append((request.method, str(request.url)))
            assert request.method == 'POST'
            assert request.url.host == 'paid-images.invalid'
            assert request.url.path.endswith('/stub-square')
            raise asyncio.CancelledError

        return httpx.AsyncClient(transport=httpx.MockTransport(serve), trust_env=False)

    h.monkeypatch.setattr(generation, '_create_image_transport_client', transport)
    task_id = h.submit(provider_id=provider['id'])
    h.restart(task_id)
    opened = h.client.get(h.endpoint).json()
    node = next(n for n in opened['canvas']['nodes'] if n['id'] == 'result-node')
    assert node['pendingTasks'][0]['taskId'] == task_id
    task = h.wait_terminal(task_id)
    assert task['submission_unknown'] is True
    assert '可能已扣费' in task['error']
    assert [method for method, _ in h.calls] == ['POST']


@pytest.mark.parametrize('startup', [False, True], ids=['first-status-get', 'after-app-startup'])
def test_543_download_sidecar_does_not_hide_interrupted_paid_sibling(tmp_path, monkeypatch, startup):
    h = PaidImageHarness(tmp_path, monkeypatch)
    http_client = httpx.AsyncClient
    asset_url = 'https://result-assets.invalid/one.png'
    asset_calls = []
    post_count = 0
    second_polls = 0
    original_worker = None
    run_worker = api_project_library.run_project_image_task

    async def capture_original_worker(*args, **kwargs):
        nonlocal original_worker
        # The executor may wrap the worker; capture its actual task at entry.
        if original_worker is None:
            original_worker = asyncio.current_task()
        return await run_worker(*args, **kwargs)

    monkeypatch.setattr(api_project_library, 'run_project_image_task', capture_original_worker)

    def generation_transport(*_args, **_kwargs):
        async def serve(request):
            nonlocal post_count, second_polls
            h.calls.append((request.method, str(request.url)))
            assert request.url.host == 'paid-images.invalid'
            if request.method == 'POST':
                post_count += 1
                return httpx.Response(200, json={'task_id': str(post_count), 'status': 'queued'})
            assert request.method == 'GET'
            if request.url.path == '/v1/images/tasks/1':
                return httpx.Response(200, json={'status': 'completed', 'data': [{'url': asset_url}]})
            assert request.url.path == '/v1/images/tasks/2'
            second_polls += 1
            if second_polls == 1:
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    canvas = h.store.canvas(h.project)
                    node = next(node for node in canvas['nodes'] if node['id'] == 'result-node')
                    if node['images'] and any(record.get('outputs') for record in canvas['history']):
                        h.store.flush(h.project)
                        break
                    await asyncio.sleep(0.01)
                else:
                    pytest.fail('first sibling was not published')
                assert original_worker is not None
                original_worker.cancel()
                await asyncio.sleep(0)
            return httpx.Response(200, json=paid_stub_output())

        return http_client(transport=httpx.MockTransport(serve), trust_env=False)

    def asset_transport(request):
        asset_calls.append((request.method, str(request.url)))
        assert asset_calls == [('GET', asset_url)]
        payload = base64.b64decode(paid_stub_output()['data'][0]['b64_json'])
        return httpx.Response(200, stream=httpx.ByteStream(payload),
                              headers={'Content-Type': 'image/png', 'Content-Length': str(len(payload))})

    async def local_stream(url, destination, state, save, **lease):
        async def resolve(candidate):
            assert candidate == asset_url
            return candidate, {}, {}

        return await real_stream(url, destination, state, save, resolve=resolve, **lease,
            client_factory=lambda **kw: http_client(transport=httpx.MockTransport(asset_transport), **kw))

    real_stream = result_downloads.stream_result
    monkeypatch.setattr(result_downloads, 'stream_result', local_stream)
    monkeypatch.setattr(generation, '_create_image_transport_client', generation_transport)
    try:
        task_id = h.submit(count=2)
        h.restart(task_id)
        assert original_worker is not None and original_worker.cancelled()
        canvas = h.store.canvas(h.project)
        node = next(node for node in canvas['nodes'] if node['id'] == 'result-node')
        receipt = next(p['provider_task'] for p in node['pendingTasks'] if p['taskId'] == task_id)
        assert any(slot.get('task_id') == '2' for slot in receipt['slots'].values())
        assert len(node['images']) == 1
        first_output_id = node['images'][0]['output_id']
        assert second_polls == 1, h.calls
        assert asset_calls == [('GET', asset_url)]
        if startup:
            asyncio.run(result_downloads.downloads(main).startup())
        task = h.wait_terminal(task_id)
        assert task['status'] == 'succeeded', task
        assert len(task['result']['image_items']) == 2, task
        canvas = h.store.canvas(h.project)
        node = next(node for node in canvas['nodes'] if node['id'] == 'result-node')
        assert len(node['images']) == 2
        history = [row for row in canvas['history'] if row.get('task_id') == task_id]
        assert len(history) == 1 and history[0]['status'] == 'succeeded'
        assert len(history[0]['outputs']) == 2
        assert {item['output_id'] for item in history[0]['outputs']} == {item['output_id'] for item in node['images']}
        assert first_output_id in {item['output_id'] for item in node['images']}
        assert second_polls == 2, h.calls
    finally:
        h.close()
        assert post_count == 2, h.calls


def test_543_explicit_provider_failure_stays_terminal(paid_image_543):
    h = paid_image_543
    h.poll_responses = [{'status': 'failed', 'error': {'message': 'provider rejected the job'}}]
    task = h.wait_terminal(h.submit())
    assert task['status'] == 'failed', task
    assert not task.get('submission_unknown')
    assert [method for method, _ in h.calls] == ['POST', 'GET']
