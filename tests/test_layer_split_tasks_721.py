"""#721: browser task → offline native NB3 → durable layer group."""
import asyncio
import io
import json
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from PIL import Image

from tests import test_soon_native_retrieve_720 as native
from tests.test_gemini_markdown_project_698 import _POST, _png_698, native_markdown_project_698  # noqa: F401
from tests.test_result_download_proxy_682 import _restart, _wait
from tests.test_soon_async_edits_590 import _PROVIDER, soon_edits_590  # noqa: F401
from tests.test_soon_native_retrieve_720 import nb3_720  # noqa: F401


_SIZE = (128, 96)
_SPLIT = {'count': 4, 'names': ['背景', '云', '星', '标题'], 'repair_background': True}


@pytest.fixture(autouse=True)
def synthetic_layers(monkeypatch):
    def encoded(image, fmt='PNG'):
        data = io.BytesIO()
        image.save(data, fmt)
        return data.getvalue()

    # 只有最后一层遮挡中心；提前修复会把中心也换成蓝色。透明层即使字节相同也要各占一个节点。
    background = encoded(Image.new('RGB', _SIZE, 'black'), 'JPEG')
    top = Image.new('RGBA', _SIZE)
    empty = encoded(top)
    top.paste('white', (32, 16, 96, 80))
    layers = [background, empty, empty, encoded(top)]
    monkeypatch.setattr(native, '_layer_bytes', lambda: layers)
    monkeypatch.setattr(native.result_downloads, '_instances', {})
    for registry in ('CANVAS_TASKS', 'PROJECT_IMAGE_GENERATION_FUTURES', 'PROJECT_IMAGE_GENERATION_ORPHANS'):
        isolated = {}
        for module in (native.main, native.core, native.apl):
            monkeypatch.setattr(module, registry, isolated)
    with ThreadPoolExecutor(max_workers=4) as executor:
        monkeypatch.setattr(native.core, 'PROJECT_IMAGE_GENERATION_EXECUTOR', executor)
        yield


class _LastLayerOffline(native._LayerOrigin):
    def do_GET(self):
        if self.path == '/part3.png':
            return self.send_error(503)
        super().do_GET()


def _request(h, asset_id, result_id):
    node = {'id': result_id, 'type': 'smart-image', 'title': '图层拆分 · 海报', 'images': []}
    canvas = h.store.apply_mutations(h.pid, [{'op': 'upsert_node', 'node': node}],
                                     base_revision=h.store.canvas(h.pid)['revision'])
    return {'prompt': '图层拆分', 'routing_mode': 'manual', 'provider_id': _PROVIDER, 'model': native._MODEL,
            'size': '2048x2048', 'resolution': '2k', 'aspect_ratio': '1:1', 'n': 1,
            'reference_asset_ids': [asset_id], 'result_node_id': result_id, 'base_revision': canvas['revision'],
            'image_parameters': {'layer_split': _SPLIT}}


def _assert_wire(h, recovered):
    post, = h.posts
    assert post.url == _POST
    body = json.loads(post.content)
    config = body['generationConfig']
    assert config['thinkingConfig']['thinkingLevel'] == 'HIGH'
    assert config['imageConfig'] == {'aspectRatio': '4:3', 'imageSize': '2K'}
    assert 'responseFormat' not in config and 'background' not in config and 'background' not in body
    parts = body['contents'][0]['parts']
    source, = [p['inlineData'] for p in parts if 'inlineData' in p]
    assert source['data'] == native._b64(_png_698(_SIZE, 'blue'))
    prompt, = [p['text'] for p in parts if 'text' in p]
    assert all(name in prompt for name in _SPLIT['names'])
    task_id = native._client_task_id(h)
    assert set(h.queries) == ({('task', task_id)} if recovered else set())
    assert (('retrieving', ['retrieving']) in h.phases) is recovered


def _layer_media_ids(reader, pid):
    return {record['asset_id'] for record in reader.list_media(pid)}


def _resume(h, task, before):
    assert task['status'] == 'download_failed', task.get('error')
    assert {'/part0.jpg', '/part1.png', '/part2.png'} <= {path for path, _ in h.origin.hits}
    assert native._persisted_response_index(h) == []
    _restart(h)
    row = h.history_entry(h.store)
    assert row['id'] == task['download']['history_id'] and row['outputs'] == []
    assert not h.store.find_canvas_node(h.pid, 'resume').get('images')
    assert _layer_media_ids(h.store, h.pid) == before
    h.origin.RequestHandlerClass = native._LayerOrigin
    retry = h.client.post(f"/api/project-library/{h.pid}/image-result-downloads/{row['id']}/redownload")
    assert retry.status_code == 200, retry.text
    return [item['output_id'] for item in task['download']['items']]


def _assert_saved(h, result_id, before, slot_ids):
    assert native._persisted_response_index(h) == []
    with h.reopen() as reader:
        row = h.history_entry(reader)
        assert row['request_payload']['image_parameters']['layer_split'] == _SPLIT
        assert row['status'] == 'succeeded' and row['result_node_id'] == result_id
        nodes = {node['id']: node for node in reader.canvas(h.pid)['nodes']}
        group, = [n for n in nodes.values() if n['type'] == 'smart-group' and result_id in n['items']]
        assert group['title'] == '图层拆分 · 海报' and not group.get('images')
        assert group['layerSplit'] == {'requested': 4, 'returned': 4, 'recovered': result_id != 'inline'}
        assert group['items'][0] == result_id and len(set(group['items'])) == 4
        outputs = row['outputs']
        ids = [item['output_id'] for item in outputs]
        assert len(set(ids)) == 4 and all(ids)
        if slot_ids is not None:
            assert ids == slot_ids
        assert _layer_media_ids(reader, h.pid) == before | {item['asset_id'] for item in outputs}
        for i, (name, node_id, output) in enumerate(zip(_SPLIT['names'], group['items'], outputs, strict=True)):
            node = nodes[node_id]
            assert node['type'] == 'smart-image' and node['title'] == name
            image, = node['images']
            assert (image['output_id'], image['asset_id']) == (ids[i], output['asset_id'])
            assert image['layer_index'] == output['layer_index'] == i
            assert image['name'] == output['name'] == name
            with Image.open(reader.media_record(h.pid, image['asset_id'])['path']) as layer:
                assert (layer.format, layer.mode, layer.size) == ('PNG', 'RGBA', _SIZE)
                if i == 0:
                    assert layer.getpixel((0, 0)) == (0, 0, 255, 255)
                    assert layer.getpixel((64, 48)) == (0, 0, 0, 255)
                else:
                    assert layer.getchannel('A').getextrema() == (0, 255 if i == 3 else 0)


def test_721_native_layer_split_tasks(nb3_720, monkeypatch):
    h = nb3_720
    url = f'/api/project-library/{h.pid}/image-generation-tasks'
    # 分辨率变体不能取代已选的原生模型，否则取回通道和 HIGH 思考都会丢失。
    h.provider['image_models'].append(native._MODEL + '-2k')
    source = h.store.import_media(h.pid, _png_698(_SIZE, 'blue'), 'source.png', 'image/png')['asset_id']
    mask = h.store.import_media(h.pid, _png_698(_SIZE, 'white'), 'mask.png', 'image/png',
                                {'type': 'local_edit_mask'})['asset_id']
    node = {'id': 'poster', 'type': 'smart-image', 'title': '海报', 'images': [{'asset_id': source}]}
    h.store.apply_mutations(h.pid, [{'op': 'upsert_node', 'node': node}], base_revision=h.revision)
    invalid = _request(h, source, 'invalid')
    for extra in ({'reference_asset_ids': [mask]}, {'reference_asset_ids': [source, h.reference['asset_id']]},
                  {'reference_roles': ['mask']}):
        response = h.client.post(url, json={**invalid, **extra})
        if response.status_code == 202:
            h.task_id = response.json()['task_id']
            h.forget_browser_worker()
        assert response.status_code in (400, 422), (extra, response.status_code)
        assert not h.calls

    # 先断在最后一层，避免媒体库按内容去重掩盖提前归档。
    inline = h.post_reply
    for case in ('resume', 'inline', 'gateway', 'manual'):
        h.posts.clear()
        h.queries.clear()
        h.phases.clear()
        h.origin.hits.clear()
        h.post_reply = inline if case == 'inline' else lambda _: httpx.Response(524)
        if case == 'resume':
            h.origin.RequestHandlerClass = _LastLayerOffline
        if case == 'manual':
            # 同一个下载地址也可能占据两个独立图层槽位。
            urls = native._layer_urls()
            monkeypatch.setattr(native, '_layer_urls', lambda: [urls[0], urls[1], urls[1], urls[3]])
            h.tasks = ['running']
            monkeypatch.setattr(native.snr, 'candidate_deadline', lambda: asyncio.get_running_loop().time() + 0.2)
        before = _layer_media_ids(h.store, h.pid)
        response = h.client.post(url, json=_request(h, source, case))
        assert response.status_code == 202, response.text
        h.task_id = response.json()['task_id']
        try:
            task = _wait(h)
            slots = _resume(h, task, before) if case == 'resume' else None
            if case == 'manual':
                assert task.get('can_recover'), task.get('error')
                h.tasks = ['success']
                recovery = h.client.get(f'{url}/{h.task_id}?recover=1')
                assert recovery.status_code == 200, recovery.text
            if case in ('resume', 'manual'):
                task = _wait(h)
            _assert_wire(h, case != 'inline')
            assert task['status'] == 'succeeded', task.get('error')
            if case == 'gateway':
                assert {path for path, _ in h.origin.hits} == set(h.origin.images)
            _assert_saved(h, case, before, slots)
            if case == 'inline':
                # #491：相同透明图各自成层，撤销也必须回到被删的节点。
                row = h.history_entry(h.store)
                output = row['outputs'][2]
                removed = h.store.delete_generated_original(
                    h.pid, output['asset_id'], base_revision=h.store.canvas(h.pid)['revision'], history_id=row['id'],
                    output_id=output['output_id'], output_index=2)
                assert not h.store.find_canvas_node(h.pid, output['layer_node_id']).get('images')
                h.store.restore_deleted_original(h.pid, output['asset_id'], base_revision=removed['canvas']['revision'],
                                                 deletion_id=removed['deleted']['deletion_id'])
                _assert_saved(h, case, before, slots)
        finally:
            h.forget_browser_worker()
