"""#681: one browser matting task → one offline provider POST → durable transparent objects."""
import io
import json
from pathlib import Path

import pytest
from PIL import Image

from tests import test_gemini_markdown_project_698 as origin, test_soon_async_edits_590 as edits
from tests import test_soon_native_retrieve_720 as native
from tests.test_gemini_markdown_project_698 import _png_698, native_markdown_project_698  # noqa: F401
from tests.test_result_download_proxy_682 import _wait
from tests.test_soon_async_edits_590 import soon_edits_590  # noqa: F401
from tests.test_soon_native_retrieve_720 import nb3_720  # noqa: F401
from tests.test_soon_runware_nb3_680 import _NB3, _SUBMIT, nb3_680  # noqa: F401

_SIZE = (128, 96)


def _cutout_png(color):
    data = io.BytesIO()
    image = Image.new('RGBA', _SIZE)
    image.paste(color, (32, 24, 96, 72))
    image.save(data, 'PNG')
    return data.getvalue()


def _assert_cutouts(h, matting, colors):
    with h.reopen() as reader:
        row = h.history_entry(reader)
        assert row['request_payload']['image_parameters']['matting'] == matting
        nodes = {n['id']: n for n in reader.canvas(h.pid)['nodes']}
        source, = nodes['source']['images']
        assert source['asset_id'] == h.reference['asset_id']
        assert Path(reader.media_record(h.pid, source['asset_id'])['path']).read_bytes() == h.reference_bytes
        groups = [n for n in nodes.values() if n['type'] == 'smart-group']
        if len(colors) > 1:
            group, = groups
            ids = group['items']
            assert ids[0] == 'result' and len(set(ids)) == len(colors)
            assert [nodes[key]['title'] for key in ids] == matting['objects']
        else:
            assert not groups
            ids = ['result']
        for key, output, color in zip(ids, row['outputs'], colors, strict=True):
            image, = nodes[key]['images']
            assert image['asset_id'] == output['asset_id']
            assert image['has_alpha'] and output['has_alpha']
            with Image.open(reader.media_record(h.pid, image['asset_id'])['path']) as cutout:
                assert (cutout.format, cutout.mode, cutout.size) == ('PNG', 'RGBA', _SIZE)
                assert cutout.getpixel((0, 0))[3] == 0
                assert cutout.getpixel((64, 48)) == (*color, 255)


@pytest.mark.parametrize('objects,placement', [(['狐狸'], 'center'), (['狐狸', '松树'], 'original')],
                         ids=['runware-single', 'native-multi'])
def test_681_image_matting_task(request, monkeypatch, objects, placement):
    colors = [(255, 0, 0), (0, 255, 0)][:len(objects)]
    monkeypatch.setattr(edits, '_png_590', lambda color: _png_698(_SIZE, color))
    matting = {'objects': objects, 'placement': placement}
    if len(objects) == 1:
        h = request.getfixturevalue('nb3_680')
        h.output = _cutout_png(colors[0])
        route = dict(model=_NB3, resolution='1k', size='1024x1024', background='transparent', output_format='png')
    else:
        monkeypatch.setattr(origin, '_png_698', lambda size, color: _png_698(_SIZE, color))
        monkeypatch.setattr(native, '_LAYERS', ('fox.png', 'tree.png'))
        monkeypatch.setattr(native, '_layer_bytes', lambda: [_cutout_png(c) for c in colors])
        h = request.getfixturevalue('nb3_720')
        # 让两张 PNG 走真实下载队列；网关超时只能按原任务号取回。
        h.post_reply = native._gateway_timeout
        route = dict(model=native._MODEL, resolution='2k', size='2048x2048')
    url = f'/api/project-library/{h.pid}/image-generation-tasks'
    refs = [h.reference['asset_id']]
    payload = dict(route, prompt='抠出物体', routing_mode='manual', provider_id=edits._PROVIDER, n=1,
                   reference_asset_ids=refs, result_node_id='result', base_revision=h.revision,
                   image_parameters={'matting': matting})

    def reject(**changes):
        response = h.client.post(url, json={**payload, **changes})
        if response.status_code == 202:
            h.task_id = response.json()['task_id']
            h.forget_browser_worker()
        assert response.status_code in (400, 422), (changes, response.status_code)
        assert not h.calls

    h.provider['enabled'] = False
    reject()
    h.provider['enabled'] = True
    if len(objects) == 1:
        for bad in ([], ['  '], ['狐' * 121], ['狐狸', '松树']):
            reject(image_parameters={'matting': {**matting, 'objects': bad}})
        reject(background='default')
    else:
        for bad in (['狐狸'], list('一二三四五六七'), ['狐狸', ' ']):
            reject(image_parameters={'matting': {**matting, 'objects': bad}})
        reject(image_parameters={'matting': {**matting, 'placement': 'stretch'}})
        reject(reference_asset_ids=refs * 2)
        reject(reference_roles=['mask'])
        reject(loop_intent={'run_settings': None, 'prompt_html': '', 'english': False})
        reject(n=2)
    response = h.client.post(url, json=payload)
    assert response.status_code == 202, response.text
    h.task_id = response.json()['task_id']
    try:
        task = _wait(h)
        assert task['status'] == 'succeeded', task.get('error')
    finally:
        h.forget_browser_worker()
    post, = h.posts
    if len(objects) == 1:
        assert post.url == _SUBMIT
        body, = json.loads(post.content)
        assert body['settings']['background'] == 'transparent'
        assert (body['outputFormat'], body['width'], body['height']) == ('PNG', 1152, 864)
        assert len(body['inputs']['referenceImages']) == 1
        prompt = body['positivePrompt']
    else:
        assert post.url == origin._POST
        body = json.loads(post.content)
        config = body['generationConfig']['imageConfig']
        assert config == {'aspectRatio': '4:3', 'imageSize': '2K', 'background': 'TRANSPARENT'}
        parts = body['contents'][0]['parts']
        assert [p['inlineData']['data'] for p in parts if 'inlineData' in p] == [native._b64(h.reference_bytes)]
        prompt, = [p['text'] for p in parts if 'text' in p]
        assert set(h.queries) == {('task', native._client_task_id(h))}
    assert all(name in prompt for name in objects)
    _assert_cutouts(h, matting, colors)
