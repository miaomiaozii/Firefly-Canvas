import base64
from threading import Event

import httpx
import pytest

from app.services import result_downloads
from tests.test_project_paid_image_recovery_543 import PaidImageHarness, paid_stub_output


@pytest.mark.parametrize(('edit', 'image_transport'), [
    ('delete', 'inline'), ('undo-before-result', 'inline'), ('move', 'inline'),
    ('delete', 'url'), ('undo-before-result', 'url'), ('move', 'url'),
    ('undo-during-download', 'url'),
])
def test_paid_image_finishes_without_recreating_its_deleted_target(tmp_path, monkeypatch, edit, image_transport):
    harness = PaidImageHarness(tmp_path, monkeypatch)
    polled, release = Event(), Event()
    downloading, finish_download = Event(), Event()
    png = base64.b64decode(paid_stub_output()['data'][0]['b64_json'])
    asset_url = 'https://result-assets.invalid/retained.png'
    asset_requests = []
    if image_transport == 'url':
        harness.poll_responses = [{'status': 'completed', 'data': [{'url': asset_url}]}]
        real_stream = result_downloads.stream_result

        def serve_asset(request):
            asset_requests.append((request.method, str(request.url)))
            assert asset_requests == [('GET', asset_url)]
            if edit == 'undo-during-download':
                downloading.set()
                assert finish_download.wait(8), 'test never released the asset GET'
            return httpx.Response(200, stream=httpx.ByteStream(png),
                                  headers={'Content-Type': 'image/png', 'Content-Length': str(len(png))})

        async def stream_asset(url, destination, state, save):
            async def resolve(candidate):
                assert candidate == asset_url
                return candidate, {}, {}

            return await real_stream(url, destination, state, save, resolve=resolve,
                client_factory=lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(serve_asset), **kw))

        monkeypatch.setattr(result_downloads, 'stream_result', stream_asset)

    def hold_paid_result():
        polled.set()
        assert release.wait(8), 'test never released the provider result'

    def patch(*mutations):
        current = harness.client.get(harness.endpoint).json()['canvas']
        response = harness.client.patch(harness.endpoint + '/canvas', json={
            'base_revision': current['revision'], 'client_id': 'image-target-560',
            'mutations': list(mutations),
        })
        assert response.status_code == 200, response.text
        return current

    harness.before_poll = hold_paid_result
    try:
        task_id = harness.submit()
        assert polled.wait(8)
        assert harness.posts == 1
        if edit == 'undo-during-download':
            release.set()
            assert downloading.wait(8)
        if edit == 'move':
            canvas = harness.client.get(harness.endpoint).json()['canvas']
            node = next(n for n in canvas['nodes'] if n['id'] == 'result-node')
            patch({'op': 'upsert_node', 'node': {**node, 'x': 900, 'y': 700}})
        else:
            before = patch({'op': 'remove_node', 'node_id': 'result-node'},
                           {'op': 'upsert_node', 'node': {'id': 'other', 'type': 'smart-prompt'}})
            old_node = next(n for n in before['nodes'] if n['id'] == 'result-node')
            if edit != 'delete':
                patch({'op': 'upsert_node', 'node': old_node})
        release.set()
        finish_download.set()
        task = harness.wait_terminal(task_id)
        assert task['status'] == 'succeeded', task.get('error')
        result = task['result']
        assert len(result['image_items']) == 1
        image = result['image_items'][0]
        asset = harness.client.get(image['url'])
        assert asset.status_code == 200
        assert asset.content == png
        assert len(asset_requests) == (1 if image_transport == 'url' else 0)
        harness.restart(task_id)
        opened = harness.client.get(harness.endpoint).json()['canvas']
        records = [h for h in opened['history'] if h.get('task_id') == task_id]
        assert len(records) == 1 and records[0]['status'] == 'succeeded'
        assert [item['output_id'] for item in records[0]['outputs']] == [image['output_id']]
        nodes = [n for n in opened['nodes'] if n['id'] == 'result-node']
        if edit == 'move':
            assert (nodes[0]['x'], nodes[0]['y']) == (900, 700)
            assert nodes[0]['images'][0]['asset_id'] == image['asset_id']
            assert not records[0].get('result_node_note')
        else:
            assert records[0]['result_node_note'] == '原节点已删除'
            if edit == 'delete':
                assert not nodes
                patch({'op': 'upsert_node', 'node': old_node})
            else:
                assert nodes and not nodes[0].get('images')
            replay = harness.client.get(harness.task_url(task_id)).json()
            assert replay['result']['final_node'] is None
            assert replay['result']['project_node_applied'] is True  # Suppresses the browser's attach fallback.
            assert replay['result']['image_items'][0]['output_id'] == image['output_id']
            restored = harness.client.get(harness.endpoint).json()['canvas']['nodes']
            assert not next(n for n in restored if n['id'] == 'result-node').get('images')
        assert [method for method, _ in harness.calls] == ['POST', 'GET']
    finally:
        release.set()
        finish_download.set()
        harness.close()
