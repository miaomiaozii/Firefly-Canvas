"""#543 public API with an offline image provider and real ProjectStore snapshots."""
import asyncio
import base64
import io
from threading import Event
import time

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

import main
from app.routers.api_project_library import shutdown_project_generation_tasks
from app.services import generation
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

    def submit(self, *, provider_id=PROVIDER['id']):
        response = self.client.post(self.endpoint + '/image-generation-tasks', json={
            'prompt': 'synthetic image', 'routing_mode': 'auto', 'provider_id': provider_id,
            'size': '1024x1024', 'width': 1024, 'height': 1024, 'aspect_ratio': '1:1', 'resolution': '1k',
            'reference_asset_ids': [], 'media_type': 'image', 'result_node_id': 'result-node', 'base_revision': 1,
            'idempotency_key': 'fixture-543',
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
            if result['status'] in {'succeeded', 'failed', 'timeout'}:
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


def test_543_restart_does_not_poll_with_different_credentials(paid_image_543):
    h = paid_image_543
    h.poll_responses = [asyncio.CancelledError()]
    task_id = h.submit()
    h.restart(task_id)
    h.monkeypatch.setattr(main, 'api_headers', lambda **_kwargs: {'Authorization': 'Bearer different-account'})
    task = h.wait_terminal(task_id)
    assert task['submission_unknown'] is True
    assert '可能已扣费' in task['error']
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


def test_543_explicit_provider_failure_stays_terminal(paid_image_543):
    h = paid_image_543
    h.poll_responses = [{'status': 'failed', 'error': {'message': 'provider rejected the job'}}]
    task = h.wait_terminal(h.submit())
    assert task['status'] == 'failed', task
    assert not task.get('submission_unknown')
    assert [method for method, _ in h.calls] == ['POST', 'GET']
