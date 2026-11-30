"""#543 fal recovery at the project API with real snapshots and no upstream network."""
import asyncio
import base64
from collections import deque
import io
import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

import main
from app import services
from app.services import generation
from firefly_projects import ProjectStore


HOST = 'https://fal-queue.invalid'
MODEL = 'stub-upscale'
ENDPOINT = 'fal-ai/topaz/upscale/image'
REQUEST_ID = 'fal-paid-request-543'
REFERENCE_URL = 'https://references.invalid/input.png'
SUBMIT = ('POST', f'{HOST}/fal/{ENDPOINT}')
# Neither URL can be derived from the request ID, model, or the other URL.
STATUS = ('GET', f'{HOST}/queue-state/s42?cursor=state-token')
RESULT = ('GET', f'{HOST}/deliveries/o91/image?key=result-token')
PROVIDER = {
    'id': 'stub-fal-image', 'name': 'Fal queue stub', 'base_url': HOST + '/v1',
    'enabled': True, 'protocol': 'openai', 'image_request_mode': 'openai',
    'image_models': [MODEL], 'model_request_modes': {MODEL: 'fal'},
    'image_model_capabilities': {MODEL: {
        'sizes': ['1024x1024'], 'aspect_ratios': ['1:1'], 'resolutions': ['1k'], 'max_reference_images': 1,
        'fal_request': {'endpoint': ENDPOINT, 'path_prefix': 'fal', 'params': {'output_format': 'png'}},
    }},
}


def fal_fixture_png(color):
    buffer = io.BytesIO()
    Image.new('RGB', (3, 2), color).save(buffer, format='PNG')
    return buffer.getvalue()


class FalImageHarness:
    def __init__(self, tmp_path, monkeypatch):
        self.monkeypatch = monkeypatch
        self.root = tmp_path / 'project-store'
        self.store = ProjectStore(self.root, snapshot_delay=0)
        self.client = TestClient(main.app, base_url='http://127.0.0.1', headers={'origin': 'http://127.0.0.1'})
        self.project = self.store.create_project('Synthetic fal image')['id']
        self.reference = self.store.import_media(self.project, fal_fixture_png('blue'), 'reference.png', 'image/png')
        self.store.apply_mutations(self.project, [{'op': 'upsert_node', 'node': {
            'id': 'result-node', 'type': 'smart-image', 'images': [],
        }}], base_revision=0)
        self.endpoint = f'/api/project-library/{self.project}'
        self.task_id = None
        self.api_key = 'fal-first-fixture-account'
        self.calls = []
        self.ack = {'request_id': REQUEST_ID, 'status_url': STATUS[1], 'result_url': RESULT[1]}
        self.status_responses = deque()
        self.result_responses = deque()
        self.output = fal_fixture_png('red')
        # Keep fal's image.url shape without DNS or an external asset host.
        self.result_payload = {'image': {'url': 'data:image/png;base64,' + base64.b64encode(self.output).decode()}}
        monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', self.store)
        monkeypatch.setattr(main, 'load_api_providers', lambda: [PROVIDER])
        monkeypatch.setattr(main, 'provider_env_key_value', lambda _id: self.api_key)
        monkeypatch.setattr(services, 'fal_reference_public_url', self.relay_reference)
        monkeypatch.setattr(generation, 'RESPONSES_POLL_INTERVAL', 0.01)
        monkeypatch.setattr(generation, 'IMAGE_POLL_INTERVAL', 0.01)
        monkeypatch.setattr(generation, '_create_image_transport_client', self.transport)

    async def relay_reference(self, ref):
        assert ref['asset_id'] == self.reference['asset_id']
        return REFERENCE_URL

    def transport(self, *_args, **_kwargs):
        def serve(request):
            call = (request.method, str(request.url))
            self.calls.append(call)
            assert request.headers['Authorization'] == 'Bearer fal-first-fixture-account'
            if call == SUBMIT:
                assert json.loads(request.content)['image_url'] == REFERENCE_URL
                return httpx.Response(200, json=self.ack)
            if call == STATUS:
                scripted, fallback = self.status_responses, {'status': 'COMPLETED'}
            else:
                assert call == RESULT, f'unexpected upstream request: {call}'
                scripted, fallback = self.result_responses, self.result_payload
            reply = scripted.popleft() if scripted else fallback
            if isinstance(reply, BaseException):
                raise reply
            if reply == 'reset':
                raise httpx.ReadError('connection reset by peer', request=request) from ConnectionResetError(10054, 'connection reset by peer')
            return reply if isinstance(reply, httpx.Response) else httpx.Response(200, json=reply)

        return httpx.AsyncClient(transport=httpx.MockTransport(serve), trust_env=False)

    def submit(self):
        response = self.client.post(self.endpoint + '/image-generation-tasks', json={
            'prompt': 'synthetic upscale', 'routing_mode': 'manual', 'provider_id': PROVIDER['id'], 'model': MODEL,
            'size': '1024x1024', 'width': 1024, 'height': 1024, 'aspect_ratio': '1:1', 'resolution': '1k',
            'reference_asset_ids': [self.reference['asset_id']], 'media_type': 'image', 'result_node_id': 'result-node',
            'base_revision': 1, 'idempotency_key': 'fal-fixture-543',
        })
        assert response.status_code == 202, response.text
        self.task_id = response.json()['task_id']

    @property
    def task_url(self):
        return self.endpoint + f'/image-generation-tasks/{self.task_id}'

    def get(self, url):
        response = self.client.get(url)
        assert response.status_code == 200, response.text
        return response.json()

    def wait_terminal(self):
        deadline = time.monotonic() + 8
        while True:
            task = self.get(self.task_url + '?recover=0')
            if task['status'] in {'succeeded', 'failed', 'timeout', 'cancelled'}:
                return task
            assert time.monotonic() < deadline, f'task did not settle: {task}; upstream: {self.calls}'
            time.sleep(0.02)

    def forget_worker(self):
        deadline = time.monotonic() + 8
        while True:
            with main.CANVAS_TASK_LOCK:
                if self.task_id not in main.PROJECT_IMAGE_GENERATION_FUTURES:
                    main.CANVAS_TASKS.pop(self.task_id, None)
                    return
            assert time.monotonic() < deadline, f'worker still owns {self.task_id}; upstream: {self.calls}'
            time.sleep(0.02)

    def restart_after_acceptance(self):
        self.status_responses.append(asyncio.CancelledError())
        self.submit()
        self.forget_worker()
        assert self.calls == [SUBMIT, STATUS]
        self.store.close()
        self.store = ProjectStore(self.root, snapshot_delay=0)
        self.monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', self.store)

    def assert_archived_success(self):
        task = self.wait_terminal()
        assert task['status'] == 'succeeded', task
        image, = task['result']['image_items']
        assert task['result']['final_node']['id'] == 'result-node'
        response = self.client.get(image['url'])
        assert response.status_code == 200, response.text
        assert response.content == self.output

    def close(self):
        try:
            self.forget_worker()
        finally:
            self.client.close()
            self.store.close()
            assert [call for call in self.calls if call[0] == 'POST'] == [SUBMIT], self.calls


@pytest.fixture
def fal_image_543(tmp_path, monkeypatch):
    harness = FalImageHarness(tmp_path, monkeypatch)
    try:
        yield harness
    finally:
        harness.close()


def test_543_fal_positive_control(fal_image_543):
    h = fal_image_543
    h.submit()
    h.assert_archived_success()
    assert h.calls == [SUBMIT, STATUS, RESULT]


@pytest.mark.parametrize('transient', ['500', '429', 'html', 'reset'])
def test_543_fal_transient_status_recovers(fal_image_543, transient):
    h = fal_image_543
    h.status_responses.append({
        '500': httpx.Response(500),
        '429': httpx.Response(429, headers={'Retry-After': '0'}),
        'html': httpx.Response(200, text='<html>gateway</html>', headers={'Content-Type': 'text/html'}),
        'reset': 'reset',
    }[transient])
    h.submit()
    h.assert_archived_success()
    assert h.calls == [SUBMIT, STATUS, STATUS, RESULT]


def test_543_fal_transient_result_recovers(fal_image_543):
    h = fal_image_543
    h.result_responses.append(httpx.Response(500))
    h.submit()
    h.assert_archived_success()
    assert h.calls[:3] == [SUBMIT, STATUS, RESULT]
    assert h.calls[-1] == RESULT and h.calls.count(RESULT) == 2


def test_543_fal_restart_uses_persisted_asymmetric_urls(fal_image_543):
    h = fal_image_543
    h.restart_after_acceptance()
    canvas = h.get(h.endpoint)['canvas']
    node = next(node for node in canvas['nodes'] if node['id'] == 'result-node')
    assert h.task_id in [pending['taskId'] for pending in node.get('pendingTasks', [])], node
    h.get(h.task_url)
    h.assert_archived_success()
    assert h.calls == [SUBMIT, STATUS, STATUS, RESULT]


def test_543_fal_restart_with_changed_credentials_never_queries(fal_image_543):
    h = fal_image_543
    h.restart_after_acceptance()
    h.api_key = 'fal-second-fixture-account'
    h.get(h.task_url)
    task = h.wait_terminal()
    assert task.get('submission_unknown') is True, task
    assert '可能已扣费' in task['error']
    assert h.get(h.task_url).get('submission_unknown') is True
    assert h.calls == [SUBMIT, STATUS]


@pytest.mark.parametrize('stage', ['status', 'result'])
def test_543_fal_poll_deadline_retains_unknown_without_resubmission(fal_image_543, stage):
    h = fal_image_543
    h.monkeypatch.setattr(generation, 'RESPONSES_POLL_MAX_SECONDS', 0.10)
    script = h.status_responses if stage == 'status' else h.result_responses
    script.append(httpx.Response(429, headers={'Retry-After': '300'}))
    h.submit()
    task = h.wait_terminal()
    assert task.get('submission_unknown') is True, task
    assert task.get('upstream_task_id') == REQUEST_ID, task
    assert '可能已扣费' in task['error']
    assert h.calls == ([SUBMIT, STATUS] if stage == 'status' else [SUBMIT, STATUS, RESULT])


def test_543_fal_terminal_http_error_never_retries_get(fal_image_543):
    h = fal_image_543
    h.status_responses.append(httpx.Response(422, json={'message': 'permanent fal refusal'}))
    h.submit()
    task = h.wait_terminal()
    assert task['status'] == 'failed' and task.get('submission_unknown') is True, task
    assert h.calls == [SUBMIT, STATUS]


def test_543_fal_explicit_provider_failure_is_terminal(fal_image_543):
    h = fal_image_543
    h.status_responses.append({'status': 'ERRORED', 'logs': ['provider rejected the image']})
    h.submit()
    task = h.wait_terminal()
    assert task['status'] == 'failed' and not task.get('submission_unknown'), task
    assert 'provider rejected the image' in task['error']
    assert h.get(h.task_url)['status'] == 'failed'
    assert h.calls == [SUBMIT, STATUS]


def test_543_fal_ack_without_id_warns_and_requires_confirmation(fal_image_543):
    h = fal_image_543
    h.ack = {'status': 'IN_QUEUE'}
    h.submit()
    task = h.wait_terminal()
    assert task.get('submission_unknown') is True, task
    assert '可能已扣费' in task['error']
    retry = h.client.post(h.task_url + '/retry')
    assert retry.status_code == 409, retry.text
    assert retry.json()['detail']['code'] == 'image_submission_unknown'
    assert h.calls == [SUBMIT]
