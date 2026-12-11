"""#543 return 4: only a pending descendant should keep a recovered image."""
import asyncio
import base64
import io
import json
from threading import Event
import time

import httpx
from PIL import Image
import pytest

import main
from firefly_projects import ProjectStore
from tests.test_project_paid_image_recovery_543 import PaidImageHarness, PROVIDER


class RetryChain543Harness(PaidImageHarness):
    def __init__(self, tmp_path, monkeypatch):
        self.provider_posts = 0
        self.api_posts = []
        self.poll_modes = {}
        self.held = Event()
        self.release = Event()
        super().__init__(tmp_path, monkeypatch)

    def transport(self, *_args, **_kwargs):
        async def serve(request):
            self.calls.append((request.method, request.url.path))
            assert request.url.host == 'paid-images.invalid'
            if request.method == 'POST':
                assert request.url.path == '/v1/images/generations'
                self.provider_posts += 1
                return httpx.Response(200, json={'task_id': f'lineage-{self.provider_posts}', 'status': 'queued'})
            assert request.method == 'GET' and request.url.path.startswith('/v1/images/tasks/lineage-')
            index = int(request.url.path.rsplit('-', 1)[1])
            assert 1 <= index <= self.provider_posts
            mode = self.poll_modes.get(index)
            if mode == 'unknown':
                return httpx.Response(403)
            if mode == 'interrupt':
                raise asyncio.CancelledError
            if mode == 'held':
                self.held.set()
                async with asyncio.timeout(10):
                    while not self.release.is_set():
                        await asyncio.sleep(0.01)
            output = io.BytesIO()
            Image.new('RGB', (3, 2), (index, 0, 0)).save(output, format='PNG')
            return httpx.Response(200, json={'status': 'completed', 'data': [
                {'b64_json': base64.b64encode(output.getvalue()).decode()},
            ]})

        return httpx.AsyncClient(transport=httpx.MockTransport(serve), trust_env=False)

    def post(self, operation, url, **kwargs):
        response = self.client.post(url, **kwargs)
        self.api_posts.append((operation, response.status_code))
        if response.status_code == 202:
            self.ids.append(response.json()['task_id'])
        return response

    def start(self, name):
        response = self.post(name, self.endpoint + '/image-generation-tasks', json={
            'prompt': 'synthetic image', 'routing_mode': 'auto', 'provider_id': PROVIDER['id'],
            'size': '1024x1024', 'width': 1024, 'height': 1024, 'aspect_ratio': '1:1', 'resolution': '1k',
            'reference_asset_ids': [], 'media_type': 'image', 'result_node_id': 'result-node',
            'base_revision': self.canvas()['revision'], 'idempotency_key': f'lineage-543-{name}', 'n': 1,
        })
        assert response.status_code == 202, response.text
        return response.json()['task_id']

    def acknowledge_retry(self, task_id):
        url = self.task_url(task_id) + '/retry'
        refused = self.post('retry-unconfirmed', url)
        assert refused.status_code == 409 and refused.json()['detail']['code'] == 'image_submission_unknown'
        response = self.post('retry-confirmed', url + '?acknowledge_possible_charge=1')
        assert response.status_code == 202, response.text
        assert response.json()['retry_of_task_id'] == task_id
        return response.json()['task_id']

    def get_task(self, task_id, recover=0):
        response = self.client.get(self.task_url(task_id), params={'recover': recover})
        assert response.status_code == 200, response.text
        return response.json()

    def canvas(self):
        response = self.client.get(self.endpoint)
        assert response.status_code == 200, response.text
        return response.json()['canvas']

    def drain(self):
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            with main.CANVAS_TASK_LOCK:
                if not any(task_id in main.PROJECT_IMAGE_GENERATION_FUTURES for task_id in self.ids):
                    return
            time.sleep(0.01)
        pytest.fail('retry chain provider worker did not stop')

    def reopen(self):
        self.drain()
        with main.CANVAS_TASK_LOCK:
            for task_id in self.ids:
                main.CANVAS_TASKS.pop(task_id, None)
        self.store.close()
        self.store = ProjectStore(self.root, snapshot_delay=0)
        self.monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', self.store)


@pytest.fixture
def retry_chain_return4_543(tmp_path, monkeypatch):
    harness = RetryChain543Harness(tmp_path, monkeypatch)
    try:
        yield harness
    finally:
        harness.release.set()
        try:
            harness.drain()
        finally:
            harness.close()


@pytest.mark.parametrize('existing', [False, True], ids=['empty', 'existing'])
@pytest.mark.parametrize('mode,depth,reopen', [
    ('retry', 1, False), ('retry', 2, False), ('retry', 2, True), ('retry', 3, True),
    ('fresh-while-recovering', 2, True), ('fresh-control', 0, False),
], ids=['retry-1', 'retry-2', 'retry-2-reopened', 'retry-3-reopened', 'fresh-while-recovering', 'fresh-control'])
def test_543_return4_image_retry_ancestry(retry_chain_return4_543, existing, mode, depth, reopen):
    h = retry_chain_return4_543
    api_posts = []
    original_outputs = []
    if existing:
        seed = h.wait_terminal(h.start('seed'))
        assert seed['status'] == 'succeeded', seed
        original_outputs = [image['output_id'] for image in seed['result']['image_items']]
        assert len(original_outputs) == 1
        api_posts.append(('seed', 202))

    chain = []
    if depth:
        h.poll_modes[h.provider_posts + 1] = 'unknown'
        chain.append(h.start('original'))
        api_posts.append(('original', 202))
        for step in range(depth):
            failed = h.wait_terminal(chain[-1])
            assert failed['status'] == 'failed' and failed['submission_unknown'] and failed['can_recover'], failed
            if step + 1 < depth:
                h.poll_modes[h.provider_posts + 1] = 'unknown'
                chain.append(h.acknowledge_retry(chain[-1]))
                api_posts.extend([('retry-unconfirmed', 409), ('retry-confirmed', 202)])
        if reopen:
            h.reopen()

    tail_poll = h.provider_posts + 1
    h.poll_modes[tail_poll] = 'interrupt' if reopen else 'held'
    if mode == 'retry':
        tail = h.acknowledge_retry(chain[-1])
        api_posts.extend([('retry-unconfirmed', 409), ('retry-confirmed', 202)])
    else:
        tail = h.start('fresh')
        api_posts.append(('fresh', 202))
    if reopen:
        # Restart with the last accepted provider task still pending and no worker registry.
        h.reopen()
        h.poll_modes[tail_poll] = 'held'
        assert h.get_task(tail)['status'] == 'running'
    assert h.held.wait(6), h.calls

    recovered_outputs = []
    if chain:
        original_poll = int(existing) + 1
        h.poll_modes[original_poll] = 'complete'
        recovered = h.get_task(chain[0], 1)
        assert recovered['status'] == 'succeeded' and not recovered['can_recover'], recovered
        recovered_outputs = [image['output_id'] for image in recovered['result']['image_items']]
        assert len(recovered_outputs) == 1
    in_flight = h.canvas()['nodes'][0]
    assert [task['taskId'] for task in in_flight['pendingTasks']] == [tail]
    assert [image['output_id'] for image in in_flight.get('images', [])] == original_outputs + recovered_outputs

    h.release.set()
    completed = h.wait_terminal(tail)
    assert completed['status'] == 'succeeded', completed
    h.drain()
    new_outputs = [image['output_id'] for image in completed['result']['image_items']]
    assert len(new_outputs) == 1 and new_outputs[0] not in original_outputs + recovered_outputs
    h.reopen()
    canvas = h.canvas()
    node, = canvas['nodes']
    assert not node.get('pendingTasks')
    final_outputs = [image['output_id'] for image in node['images']]
    history = {record['task_id']: record for record in canvas['history']}
    assert [image['output_id'] for image in history[tail]['outputs']] == new_outputs
    if chain:
        assert h.get_task(chain[0], 1)['status'] == 'succeeded'
        assert [image['output_id'] for image in history[chain[0]]['outputs']] == recovered_outputs
        asset, = history[chain[0]]['outputs']
        response = h.client.get(h.endpoint + '/media/' + asset['asset_id'])
        assert response.status_code == 200
        if mode == 'fresh-while-recovering':
            assert asset['output_id'] not in final_outputs
            with Image.open(io.BytesIO(response.content)) as original:
                assert original.getpixel((0, 0)) == (original_poll, 0, 0)

    submit_call = ('POST', '/v1/images/generations')
    tail_call = ('GET', f'/v1/images/tasks/lineage-{tail_poll}')
    expected_calls = [call for i in range(1, tail_poll + 1)
                      for call in (submit_call, ('GET', f'/v1/images/tasks/lineage-{i}'))]
    if reopen:
        expected_calls.append(tail_call)
    if chain:
        expected_calls.append(('GET', f'/v1/images/tasks/lineage-{original_poll}'))
    expected_outputs = original_outputs + recovered_outputs + new_outputs if mode == 'retry' else new_outputs
    print(json.dumps({'case': mode, 'depth': depth, 'reopened': reopen, 'existing': existing,
                      'api_post_count': len(h.api_posts), 'api_posts': h.api_posts,
                      'provider_post_count': h.posts, 'provider_calls': h.calls,
                      'existing_outputs': original_outputs, 'recovered_outputs': recovered_outputs,
                      'new_outputs': new_outputs, 'canvas_outputs': final_outputs,
                      'expected_canvas_outputs': expected_outputs}), flush=True)
    assert h.api_posts == api_posts and h.posts == tail_poll and h.calls == expected_calls
    assert final_outputs == expected_outputs
