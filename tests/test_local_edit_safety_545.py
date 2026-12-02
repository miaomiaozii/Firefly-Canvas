"""Public local-edit API, real Store and adapter, synthetic provider transport."""
import base64
import io
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import shutil
from threading import Event, Lock
import time

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

import main
from app.services import generation
from firefly_projects import ProjectStore


def local_edit_png_545(color, size=(12, 8)):
    buffer = io.BytesIO()
    Image.new('RGB', size, color).save(buffer, format='PNG')
    return buffer.getvalue()


class LocalEditReceiptHarness:
    def __init__(self, path, monkeypatch):
        self.store = ProjectStore(path / 'store', snapshot_delay=0)
        self.project = self.store.create_project('Local edit offline')['id']
        original = self.store.import_media(self.project, local_edit_png_545('black'), 'original.png', 'image/png')
        self.original = original['asset_id']
        self.store.apply_mutations(self.project, [
            {'op': 'upsert_node', 'node': {'id': 'source', 'type': 'smart-image', 'images': [{'asset_id': self.original}]}},
            {'op': 'upsert_node', 'node': {'id': 'other', 'type': 'smart-prompt', 'x': 10, 'text': 'other'}},
            {'op': 'upsert_node', 'node': {'id': 'local', 'type': 'local-edit', 'images': [], 'x': 20}},
            {'op': 'upsert_edge', 'edge': {'from': 'source', 'to': 'local', 'kind': 'input', 'role': 'original'}},
        ], base_revision=0)
        self.store.flush(self.project)
        self.endpoint = f'/api/project-library/{self.project}'
        self.client = TestClient(main.app, base_url='http://127.0.0.1', headers={'origin': 'http://127.0.0.1'})
        self.calls = []
        self.guard = Lock()
        self.entered = Event()
        self.release = Event()
        self.release.set()
        self.scenario = 'success'
        self.image = local_edit_png_545('red', (6, 6))
        self.asset_url = 'https://edit-545.invalid/result.png'
        provider = {
            'id': 'edit-stub', 'name': 'Edit stub', 'base_url': 'https://edit-545.invalid/v1',
            'enabled': True, 'protocol': 'openai', 'image_request_mode': 'openai-json',
            'image_models': ['stub-square'],
            'image_model_capabilities': {'stub-square': {
                'sizes': ['1024x1024'], 'aspect_ratios': ['1:1'], 'resolutions': ['1k'], 'max_reference_images': 4,
            }},
        }
        monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', self.store)
        monkeypatch.setattr(main, 'load_api_providers', lambda: [provider.copy()])
        monkeypatch.setattr(main, 'api_headers', lambda **_kwargs: {'Authorization': 'Bearer synthetic-only-545'})
        monkeypatch.setattr(generation, '_create_image_transport_client', self.transport)

    def transport(self, *_args, **_kwargs):
        def serve(request):
            assert request.url.host == 'edit-545.invalid', request.url
            with self.guard:
                self.calls.append((request.method, request.url.path))
            if request.method == 'GET':
                assert request.url.path == '/result.png'
                return httpx.Response(200, content=self.image, headers={'Content-Type': 'image/png'})
            assert request.method == 'POST'
            assert request.url.path in {'/v1/images/generations', '/v1/images/edits'}
            self.entered.set()
            assert self.release.wait(20), 'test did not release provider'
            if self.scenario == 'url':
                return httpx.Response(200, json={'data': [{'url': self.asset_url}]})
            if self.scenario == 'private-url':
                return httpx.Response(200, json={'data': [{'url': 'http://127.0.0.1:1/private.png'}]})
            if self.scenario == 'auth':
                return httpx.Response(401, json={'error': {'message': 'invalid API key synthetic-only-545'}})
            if self.scenario == 'params':
                return httpx.Response(400, json={'error': {'code': 'invalid_size', 'message': 'secret synthetic-only-545'}})
            if self.scenario == 'content':
                return httpx.Response(400, json={'error': {'code': 'content_policy_violation', 'message': 'secret synthetic-only-545'}})
            if self.scenario == 'rate':
                return httpx.Response(429, json={'error': {'code': 'rate_limit_exceeded', 'message': 'secret synthetic-only-545'}})
            if self.scenario == 'quota':
                return httpx.Response(402, json={'error': {'code': 'insufficient_quota', 'message': 'secret synthetic-only-545'}})
            if self.scenario == 'network':
                raise httpx.ReadError('synthetic-only-545', request=request)
            if self.scenario == 'unknown':
                return httpx.Response(502, text='unverified response')
            if self.scenario == 'damaged':
                content = b'invalid image bytes'
            else:
                content = self.image
            return httpx.Response(200, json={'data': [{'b64_json': base64.b64encode(content).decode()}]})
        return httpx.AsyncClient(transport=httpx.MockTransport(serve), trust_env=False)

    @property
    def posts(self):
        return sum(method == 'POST' for method, _ in self.calls)

    def submit(self, **changes):
        return self.client.post(self.endpoint + '/local-edit', json={
            'original_asset_id': self.original, 'prompt': 'offline edit', 'mode': 'modify',
            'selection': [1, 1, 7, 7], 'aspect_ratio': '1:1', 'size': '1024x1024',
            'resolution': '1k', 'result_node_id': 'local', 'base_revision': 1,
            'idempotency_key': 'local-edit-545-test', **changes,
        })

    def canvas(self):
        reply = self.client.get(self.endpoint)
        assert reply.status_code == 200, reply.text
        return reply.json()['canvas']

    def change_canvas(self, operation):
        reply = self.client.patch(self.endpoint + '/canvas', json={
            'base_revision': self.canvas()['revision'], 'mutations': [operation],
        })
        assert reply.status_code == 200, reply.text

    def history(self):
        return [entry for entry in self.canvas()['history'] if entry.get('type') == 'local-edit']


@pytest.fixture
def local_edit_545(tmp_path, monkeypatch):
    harness = LocalEditReceiptHarness(tmp_path, monkeypatch)
    try:
        yield harness
    finally:
        harness.release.set()
        harness.client.close()
        harness.store.close()


def test_545_rebase_only_output_on_latest_canvas(local_edit_545):
    h = local_edit_545
    h.release.clear()
    with ThreadPoolExecutor(max_workers=1) as pool:
        job = pool.submit(h.submit)
        try:
            assert h.entered.wait(10)
            node = next(item for item in h.canvas()['nodes'] if item['id'] == 'local')
            pending, = node.get('pendingTasks') or []
            assert pending['kind'] == 'local-edit' and pending['created_at'] > 0
            h.change_canvas({'op': 'upsert_node', 'node': {'id': 'other', 'type': 'smart-prompt', 'x': 500, 'text': 'moved'}})
        finally:
            h.release.set()
        response = job.result(timeout=15)
    assert h.posts == 1, h.calls
    assert response.status_code == 200, response.text
    canvas = h.canvas()
    assert next(node for node in canvas['nodes'] if node['id'] == 'other')['x'] == 500
    output_id = response.json()['assets']['output']['asset_id']
    assert next(node for node in canvas['nodes'] if node['id'] == 'local')['images'][0]['asset_id'] == output_id
    assert len(h.history()) == 1


def test_545_deleted_target_retains_archived_result_without_resurrection(local_edit_545):
    h = local_edit_545
    h.release.clear()
    with ThreadPoolExecutor(max_workers=1) as pool:
        job = pool.submit(h.submit)
        try:
            assert h.entered.wait(10)
            h.change_canvas({'op': 'remove_node', 'node_id': 'local'})
        finally:
            h.release.set()
        response = job.result(timeout=15)
    assert h.posts == 1, h.calls
    assert response.status_code == 200, response.text
    assert not any(node['id'] == 'local' for node in h.canvas()['nodes'])
    output_id = response.json()['assets']['output']['asset_id']
    assert h.history()[0]['output_asset_id'] == output_id
    assert h.client.get(h.endpoint + '/media/' + output_id).status_code == 200


@pytest.mark.parametrize('change', ['replace-source', 'recreate-target'])
def test_545_changed_binding_keeps_new_node_and_archives_result(local_edit_545, change):
    h = local_edit_545
    replacement = h.store.import_media(h.project, local_edit_png_545('blue'), 'replacement.png', 'image/png')['asset_id']
    h.release.clear()
    with ThreadPoolExecutor(max_workers=1) as pool:
        job = pool.submit(h.submit)
        try:
            assert h.entered.wait(10)
            if change == 'replace-source':
                h.change_canvas({'op': 'upsert_node', 'node': {
                    'id': 'source', 'type': 'smart-image', 'images': [{'asset_id': replacement}],
                }})
            else:
                h.change_canvas({'op': 'remove_node', 'node_id': 'local'})
                h.change_canvas({'op': 'upsert_node', 'node': {'id': 'local', 'type': 'local-edit', 'images': [], 'x': 90}})
                h.change_canvas({'op': 'upsert_edge', 'edge': {'from': 'source', 'to': 'local', 'kind': 'input', 'role': 'original'}})
        finally:
            h.release.set()
        response = job.result(timeout=15)
    assert h.posts == 1, h.calls
    assert response.status_code == 200, response.text
    assert response.json()['node'] is None
    opened = h.canvas()
    node = next(item for item in opened['nodes'] if item['id'] == 'local')
    assert not node.get('pendingTasks') and not node['images']
    if change == 'recreate-target':
        assert node['x'] == 90
    else:
        source = next(item for item in opened['nodes'] if item['id'] == 'source')
        assert source['images'][0]['asset_id'] == replacement
    output_id = response.json()['assets']['output']['asset_id']
    assert h.history()[0]['output_asset_id'] == output_id
    assert h.client.get(h.endpoint + '/media/' + output_id).status_code == 200


def test_545_equal_concurrent_requests_submit_once_and_replay_result(local_edit_545):
    h = local_edit_545
    h.release.clear()
    with ThreadPoolExecutor(max_workers=3) as pool:
        first = pool.submit(h.submit)
        try:
            assert h.entered.wait(10)
            # Different ASGI request runners share the Store, not an event loop.
            second = pool.submit(h.submit)
            third = pool.submit(h.submit)
            deadline = time.monotonic() + 4
            while h.posts < 3 and not (second.done() and third.done()) and time.monotonic() < deadline:
                time.sleep(0.01)
        finally:
            h.release.set()
        responses = [job.result(timeout=15) for job in (first, second, third)]
    assert h.posts == 1, h.calls
    assert all(response.status_code in {200, 202} for response in responses), [response.text for response in responses]
    replay = h.submit()
    assert replay.status_code == 200, replay.text
    assert replay.json()['assets']['output']['asset_id'] == first.result().json()['assets']['output']['asset_id']
    conflict = h.submit(prompt='different request')
    assert conflict.status_code == 409, conflict.text
    assert h.posts == 1, h.calls
    assert len(h.history()) == 1


def test_545_url_result_uses_normal_image_archive(local_edit_545, monkeypatch):
    h = local_edit_545
    h.scenario = 'url'
    async def approve_fixture_url(url):
        assert url == h.asset_url
        return url, {}, {}

    monkeypatch.setattr(generation, 'ensure_public_generation_target', approve_fixture_url)
    response = h.submit()
    assert h.posts == 1, h.calls
    assert response.status_code == 200, response.text
    assert h.calls[-1] == ('GET', '/result.png')
    output_id = response.json()['assets']['output']['asset_id']
    assert h.history()[0]['output_asset_id'] == output_id


@pytest.mark.parametrize('scenario,code,unknown', [
    ('auth', 'local_edit_auth', False),
    ('params', 'local_edit_invalid_params', False),
    ('content', 'local_edit_content_rejected', False),
    ('rate', 'local_edit_rate_limited', False),
    ('quota', 'local_edit_quota', False),
    ('network', 'local_edit_network', True),
    ('damaged', 'local_edit_invalid_image', False),
    ('unknown', 'local_edit_submission_unknown', True),
])
def test_545_provider_failure_is_visible_and_durable(local_edit_545, scenario, code, unknown):
    h = local_edit_545
    h.scenario = scenario
    # A generated invalid image must become a real API response, not an unhandled exception.
    h.client.close()
    h.client = TestClient(main.app, base_url='http://127.0.0.1', raise_server_exceptions=False,
                          headers={'origin': 'http://127.0.0.1'})
    response = h.submit()
    assert h.posts == 1, h.calls
    assert response.status_code not in {200, 500}, response.text
    detail = response.json()['detail']
    assert isinstance(detail, dict), detail
    assert detail['code'] == code
    assert detail['submission_unknown'] is unknown
    assert ('可能已扣费' in detail['message']) is unknown
    assert len(h.history()) == 1
    assert h.history()[0]['status'] == 'failed'
    assert h.history()[0]['code'] == code
    assert h.history()[0]['submission_unknown'] is unknown
    assert h.submit().json() == response.json()
    assert h.posts == 1, h.calls
    assert 'synthetic-only-545' not in response.text
    assert 'synthetic-only-545' not in str(h.history())


def test_545_oversized_decoded_result_settles_as_invalid_image(local_edit_545, monkeypatch):
    h = local_edit_545
    h.image = local_edit_png_545('red', (64, 64))
    monkeypatch.setattr(Image, 'MAX_IMAGE_PIXELS', 128)
    response = h.submit()
    assert response.status_code == 502, response.text
    assert response.json()['detail']['code'] == 'local_edit_invalid_image'
    assert h.history()[0]['code'] == 'local_edit_invalid_image'
    assert not next(node for node in h.canvas()['nodes'] if node['id'] == 'local').get('pendingTasks')
    assert h.posts == 1, h.calls


def test_545_private_result_url_is_never_fetched(local_edit_545):
    h = local_edit_545
    h.scenario = 'private-url'
    response = h.submit()
    assert h.calls == [('POST', '/v1/images/generations')]
    assert response.status_code not in {200, 500}, response.text
    assert h.history()[0]['status'] == 'failed'
    assert not any(node.get('images') for node in h.canvas()['nodes'] if node['id'] == 'local')


def test_545_second_key_cannot_charge_while_running(local_edit_545):
    h = local_edit_545
    h.release.clear()
    with ThreadPoolExecutor(max_workers=2) as pool:
        job = pool.submit(h.submit)
        try:
            assert h.entered.wait(10)
            response = pool.submit(h.submit, idempotency_key='other-key', base_revision=h.canvas()['revision'])
            deadline = time.monotonic() + 4
            while h.posts < 2 and not response.done() and time.monotonic() < deadline:
                time.sleep(0.01)
        finally:
            h.release.set()
        assert job.result(timeout=15).status_code == 200
        assert response.result(timeout=15).status_code == 409
    assert h.posts == 1, h.calls


def test_545_real_startup_marks_interrupted_without_a_second_post(local_edit_545, tmp_path, monkeypatch):
    h = local_edit_545
    h.release.clear()
    crash_root = tmp_path / 'crash-checkpoint'
    with ThreadPoolExecutor(max_workers=1) as pool:
        job = pool.submit(h.submit)
        try:
            assert h.entered.wait(10)
            # A new Store sees only the bytes that existed at the provider boundary.
            shutil.copytree(Path(h.store.root), crash_root)
        finally:
            h.release.set()
        assert job.result(timeout=15).status_code == 200
    restarted_store = ProjectStore(crash_root, snapshot_delay=0)
    monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', restarted_store)
    with TestClient(main.app, base_url='http://127.0.0.1', headers={'origin': 'http://127.0.0.1'}) as restarted:
        replay = restarted.post(h.endpoint + '/local-edit', json={
            'original_asset_id': h.original, 'prompt': 'offline edit', 'mode': 'modify',
            'selection': [1, 1, 7, 7], 'aspect_ratio': '1:1', 'size': '1024x1024',
            'resolution': '1k', 'result_node_id': 'local', 'base_revision': 1,
            'idempotency_key': 'local-edit-545-test',
        })
        assert h.posts == 1, h.calls
        assert replay.status_code in {409, 502}, replay.text
        assert replay.json()['detail']['code'] == 'local_edit_submission_unknown'
        assert '可能已扣费' in replay.json()['detail']['message']
        opened = restarted.get(h.endpoint).json()['canvas']
        history = [entry for entry in opened['history'] if entry.get('type') == 'local-edit']
        assert len(history) == 1 and history[0]['submission_unknown'] is True
        assert not next(item for item in opened['nodes'] if item['id'] == 'local').get('pendingTasks')
