import base64
from threading import Event

import httpx
import pytest

from app.services import result_downloads
from tests.test_project_paid_image_recovery_543 import PaidImageHarness, paid_stub_output


def stub_detached_result_download(harness, monkeypatch, asset_url, png, before_download=None):
    requests = []
    harness.poll_responses = [{'status': 'completed', 'data': [{'url': asset_url}]}]
    real_stream = result_downloads.stream_result

    def serve_asset(request):
        requests.append((request.method, str(request.url)))
        assert requests == [('GET', asset_url)]
        if before_download:
            before_download()
        return httpx.Response(200, stream=httpx.ByteStream(png),
                              headers={'Content-Type': 'image/png', 'Content-Length': str(len(png))})

    async def stream_asset(url, destination, state, save, **lease):
        async def resolve(candidate):
            assert candidate == asset_url
            return candidate, {}, {}

        return await real_stream(url, destination, state, save, resolve=resolve, **lease,
            client_factory=lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(serve_asset), **kw))

    monkeypatch.setattr(result_downloads, 'stream_result', stream_asset)
    return requests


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
    def hold_download():
        downloading.set()
        assert finish_download.wait(8), 'test never released the asset GET'

    asset_requests = []
    if image_transport == 'url':
        asset_requests = stub_detached_result_download(
            harness, monkeypatch, asset_url, png, hold_download if edit == 'undo-during-download' else None,
        )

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


@pytest.mark.parametrize('restore_kind', ['version', 'backup'])
@pytest.mark.parametrize(('snapshot', 'transport'), [
    ('removed', 'inline'), ('keeps-pending', 'inline'),
    ('without-pending', 'inline'), ('without-pending', 'url'),
])
def test_canvas_restore_respects_the_original_paid_image_task(
    tmp_path, monkeypatch, restore_kind, snapshot, transport,
):
    harness = PaidImageHarness(tmp_path, monkeypatch)
    polled, release = Event(), Event()
    png = base64.b64decode(paid_stub_output()['data'][0]['b64_json'])
    asset_url = 'https://result-assets.invalid/restore.png'
    asset_requests = stub_detached_result_download(harness, monkeypatch, asset_url, png) if transport == 'url' else []

    def canvas():
        response = harness.client.get(harness.endpoint)
        assert response.status_code == 200, response.text
        return response.json()['canvas']

    def prepare_snapshot(*mutations):
        # Build the pre-submission state without an HTTP save-status wait; flush remains explicit.
        canvas_state = canvas()
        saved = harness.store.apply_mutations(
            harness.project, mutations, base_revision=canvas_state['revision'],
        )
        assert saved['revision'] == canvas_state['revision'] + 1

    def save_version():
        response = harness.client.post(harness.endpoint + '/flush')
        assert response.status_code == 200, response.text
        versions = harness.client.get(harness.endpoint + '/versions')
        assert versions.status_code == 200, versions.text
        return versions.json()['versions'][0]['id']

    def hold_result():
        polled.set()
        assert release.wait(8), 'test never released the provider result'

    harness.before_poll = hold_result
    try:
        original = next(n for n in canvas()['nodes'] if n['id'] == 'result-node')
        prepare_snapshot({'op': 'remove_node', 'node_id': 'result-node'},
                         {'op': 'upsert_node', 'node': {'id': 'other', 'type': 'smart-prompt'}})
        deleted_version = save_version()
        canvas_file = harness.root / harness.project / 'canvas.json'
        deleted_snapshot = canvas_file.read_bytes()
        prepare_snapshot({'op': 'upsert_node', 'node': original})
        saved = {'removed': (deleted_version, deleted_snapshot)}
        if snapshot == 'without-pending':
            saved[snapshot] = (save_version(), canvas_file.read_bytes())
        task_id = harness.submit(base_revision=canvas()['revision'])
        assert polled.wait(8)
        assert [method for method, _ in harness.calls] == ['POST', 'GET']
        if snapshot == 'keeps-pending':
            saved[snapshot] = (save_version(), canvas_file.read_bytes())
        version, snapshot_bytes = saved[snapshot]
        if restore_kind == 'version':
            response = harness.client.post(harness.endpoint + f'/versions/{version}/restore')
        else:
            backup_name = 'canvas.json.bak-3'
            # Keep the chosen flushed snapshot independent of normal backup rotation during submission.
            canvas_file.with_name(backup_name).write_bytes(snapshot_bytes)
            response = harness.client.post(f'/api/canvases/{harness.project}/recovery/restore', json={
                'file': 'canvas.json', 'backup': backup_name,
            })
        assert response.status_code == 200, response.text
        restored = next((node for node in canvas()['nodes'] if node['id'] == 'result-node'), None)
        assert (restored is None) == (snapshot == 'removed')
        assert any(item['taskId'] == task_id for item in (restored or {}).get('pendingTasks', ())) == (
            snapshot == 'keeps-pending'
        )

        release.set()
        task = harness.wait_terminal(task_id)
        assert task['status'] == 'succeeded', task.get('error')
        assert len(task['result']['image_items']) == 1
        image = task['result']['image_items'][0]
        asset = harness.client.get(image['url'])
        assert asset.status_code == 200
        assert asset.content == png
        assert asset_requests == ([('GET', asset_url)] if transport == 'url' else [])
        if snapshot != 'keeps-pending':
            assert task['result']['final_node'] is None
            assert task['result']['project_node_applied'] is True
        harness.restart(task_id)
        durable = canvas()
        media = harness.client.get(harness.endpoint + '/media')
        assert media.status_code == 200, media.text
        assert [item['asset_id'] for item in media.json()['items']] == [image['asset_id']]
        records = [record for record in durable['history'] if record.get('task_id') == task_id]
        assert len(records) == 1 and records[0]['status'] == 'succeeded'
        assert [item['output_id'] for item in records[0]['outputs']] == [image['output_id']]
        targets = [node for node in durable['nodes'] if node['id'] == 'result-node']
        if snapshot == 'keeps-pending':
            assert len(targets) == 1 and targets[0]['images'][0]['asset_id'] == image['asset_id']
            assert not records[0].get('result_node_note')
        else:
            if snapshot == 'removed':
                assert not targets
                assert records[0]['result_node_note'] == '原节点已删除'
            else:
                assert len(targets) == 1 and not targets[0].get('images')
                assert records[0]['result_node_note'] == '画布已恢复到未等待此结果的版本'
            replay = harness.client.get(harness.task_url(task_id) + '?recover=0').json()
            assert replay['result']['final_node'] is None
            assert replay['result']['project_node_applied'] is True
        assert [method for method, _ in harness.calls] == ['POST', 'GET']
    finally:
        release.set()
        harness.close()
