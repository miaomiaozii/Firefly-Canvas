"""Real Agent admission and image transport checkpoint boundary (#578)."""
import asyncio
import base64
import io
from threading import Event

import httpx
from PIL import Image

from app.services import generation
from firefly_projects import ProjectHistoryUnavailable, ProjectStore
from tests.test_agent_batch_400 import status_until
from tests.test_agent_batch_partial_560 import paid, set_nodes
from tests.test_agent_generation_failures_401 import start_batch


def _recovery_fixture_png():
    buffer = io.BytesIO()
    Image.new('RGB', (8, 8), 'red').save(buffer, 'PNG')
    return base64.b64encode(buffer.getvalue()).decode()


def test_agent_receipts_survive_before_either_provider_get(paid, monkeypatch):
    entered = Event()
    release = Event()
    posts = []
    gets = []
    encoded = _recovery_fixture_png()

    async def upstream(request):
        assert request.url.host == 'fixture-560.invalid'
        if request.method == 'POST':
            task = f'task_578_{len(posts)}'
            posts.append(task)
            return httpx.Response(200, json={'task_id': task})
        assert request.method == 'GET'
        gets.append(request.url.path.rsplit('/', 1)[-1])
        if len(gets) == 2:
            entered.set()
        while not release.is_set():
            await asyncio.sleep(.01)
        return httpx.Response(200, json={'status': 'completed', 'data': [{'b64_json': encoded}]})

    def transport(provider, **options):
        return httpx.AsyncClient(transport=httpx.MockTransport(upstream), timeout=options['timeout'])

    monkeypatch.setattr(generation, '_create_image_transport_client', transport)
    set_nodes(paid, 2)
    batch = start_batch(paid)
    try:
        assert entered.wait(5), (posts, gets)
        assert sorted(posts) == sorted(gets) == ['task_578_0', 'task_578_1']
        reopened = ProjectStore(paid.root, snapshot_delay=0)
        try:
            canvas = reopened.canvas(paid.pid)
            task, = [p for node in canvas['nodes'] for p in node.get('pendingTasks', [])]
            assert task['op_id'] and task['source_node_id'] == 'b'
            receipt = task['provider_task']
            assert sorted(slot['task_id'] for slot in receipt['slots'].values()) == sorted(posts)
        finally:
            reopened.close()
    finally:
        release.set()
        status = status_until(paid, batch, lambda body: body['status'] == 'done')
        assert status['items'][0]['status'] == 'succeeded', status
        assert len(posts) == len(gets) == 2


def test_live_unknown_agent_result_keeps_its_queryable_receipt(paid, monkeypatch):
    requests = []
    encoded = _recovery_fixture_png()

    def upstream(request):
        assert request.url.host == 'fixture-560.invalid'
        requests.append((request.method, request.url.path))
        if request.method == 'POST':
            return httpx.Response(200, json={'task_id': 'task_578_live'})
        assert request.url.path == '/v1/images/tasks/task_578_live'
        if len(requests) == 2:
            return httpx.Response(403, json={'error': 'mock poll unavailable'})
        return httpx.Response(200, json={'status': 'completed', 'data': [{'b64_json': encoded}]})

    def transport(provider, **options):
        return httpx.AsyncClient(transport=httpx.MockTransport(upstream), timeout=options['timeout'])

    monkeypatch.setattr(generation, '_create_image_transport_client', transport)
    set_nodes(paid, 1)
    batch = start_batch(paid)
    status = status_until(paid, batch, lambda body: body['status'] == 'done')
    item = status['items'][0]
    assert item['status'] == 'failed', status
    path = f'/api/project-library/{paid.pid}/image-generation-tasks/{item["task_id"]}'
    first_response = paid.client.get(path, params={'recover': 0})
    assert first_response.status_code == 200, first_response.text
    first = first_response.json()
    assert first['status'] == 'failed' and first['submission_unknown'] and first['can_recover'], first
    assert 'provider_task' not in first_response.text and 'image_poll' not in first, first
    history_id = first['result']['history_record']['id']
    assert len(requests) == 2
    result = paid.client.get(path, params={'recover': 1})
    assert result.status_code == 200, result.text
    recovered = result.json()
    assert recovered['status'] == 'succeeded', (result.text, requests)
    assert recovered['result']['history_record']['id'] == history_id
    assert len(recovered['result']['image_items']) == 1
    assert [method for method, _ in requests] == ['POST', 'GET', 'GET']


def test_provider_checkpoint_does_not_cache_history_unavailability(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path, snapshot_delay=0)
    try:
        project = store.create_project('Isolated checkpoint')['id']
        node = {'id': 'result', 'type': 'smart-image', 'images': []}
        canvas = store.apply_mutations(project, [{'op': 'upsert_node', 'node': node}], base_revision=0)
        task = {'taskId': 'agent_img_checkpoint', 'kind': 'image', 'count': 1}
        store.begin_image_generation(project, node['id'], task, base_revision=canvas['revision'])
        receipt = {'slots': {'0': {'task_id': 'upstream_checkpoint'}}}

        def unavailable(*args, **kwargs):
            raise ProjectHistoryUnavailable('history.json temporarily unavailable')

        with monkeypatch.context() as lock:
            lock.setattr(store, '_load_history', unavailable)
            assert store.canvas(project)['history_unavailable']
            store.attach_media_generation_provider_task(project, task['taskId'], receipt)
            assert store.flush(project)['history_unavailable']

        live = store.canvas(project)
        assert not live.get('history_unavailable')
        assert live['nodes'][0]['pendingTasks'][0]['provider_task'] == receipt
    finally:
        store.close()
