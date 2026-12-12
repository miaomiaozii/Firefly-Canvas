"""#681: native SVG_LAYERING → one PNG preview and a downloadable SVG companion."""
import json
import re
from xml.etree import ElementTree

import pytest

from tests import test_gemini_markdown_project_698 as origin, test_soon_async_edits_590 as edits
from tests import test_soon_native_retrieve_720 as native
from tests.test_gemini_markdown_project_698 import _png_698, native_markdown_project_698  # noqa: F401
from tests.test_result_download_proxy_682 import _wait
from tests.test_soon_async_edits_590 import soon_edits_590  # noqa: F401
from tests.test_soon_native_retrieve_720 import nb3_720  # noqa: F401


_SVG = b'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
<g onload="drop-event"><text x="4" y="20">Keep editable</text></g>
<script>drop-script</script><image href="https://drop.invalid/test.png"/></svg>'''


@pytest.mark.parametrize('gateway', [False, True], ids=['inline-svg-first', 'retrieved-png-first'])
def test_681_native_svg_attachment(request, monkeypatch, gateway):
    monkeypatch.setattr(edits, '_png_590', lambda color: _png_698((64, 64), color))
    monkeypatch.setattr(origin, '_png_698', lambda size, color: _png_698((64, 64), color))
    preview = _png_698((64, 64), 'orange')
    # 两个入口的顺序相反，不能按首项选预览；内联响应还有思考草图。
    parts = {'layers.svg': _SVG, 'preview.png': preview}
    names = tuple(reversed(parts)) if gateway else tuple(parts)
    monkeypatch.setattr(native, '_LAYERS', names)
    monkeypatch.setattr(native, '_layer_bytes', lambda: [parts[name] for name in names])
    monkeypatch.setattr(native, '_mime', lambda name: 'image/svg+xml' if name.endswith('.svg') else 'image/png')
    h = request.getfixturevalue('nb3_720')
    if gateway:
        h.post_reply = native._gateway_timeout
    project = f'/api/project-library/{h.pid}'
    response = h.client.post(f'{project}/image-generation-tasks', json={
        'prompt': '分层 SVG', 'routing_mode': 'manual', 'provider_id': edits._PROVIDER, 'model': native._MODEL,
        'size': '2048x2048', 'aspect_ratio': '1:1', 'resolution': '2k', 'n': 1, 'image_parameters': {'svg_layering': {}},
        'reference_asset_ids': [h.reference['asset_id']], 'result_node_id': 'result', 'base_revision': h.revision,
    })
    assert response.status_code == 202, response.text
    h.task_id = response.json()['task_id']
    try:
        task = _wait(h)
        assert task['status'] == 'succeeded', task.get('error')
    finally:
        h.forget_browser_worker()
    post, = h.posts
    assert post.url == origin._POST
    body = json.loads(post.content)
    config = body['generationConfig']['imageConfig']
    assert config['task'] == 'SVG_LAYERING' and config['imageSize'] == '2K' and 'tools' not in body
    content, = body['contents']
    prompt, = [part['text'] for part in content['parts'] if 'text' in part]
    assert prompt.strip() and prompt != '分层 SVG'
    image, = [part['inlineData'] for part in content['parts'] if 'inlineData' in part]
    assert image['data'] == native._b64(h.reference_bytes)
    assert h.queries == ([('task', native._client_task_id(h))] if gateway else [])
    with h.reopen() as reader:
        output, = h.history_entry(reader)['outputs']
        result, = reader.find_canvas_node(h.pid, 'result')['images']
        attachment = result['svg_attachment']
        assert output['asset_id'] == result['asset_id'] != attachment['asset_id']
        assert attachment == output['svg_attachment'] == {'asset_id': attachment['asset_id'], 'name': 'layers.svg'}
        assert re.fullmatch('[0-9a-f]{64}', attachment['asset_id'])
    assert h.client.get(f"{project}/media/{result['asset_id']}").content == preview
    download = h.client.get(f"{project}/media/{attachment['asset_id']}")
    assert download.status_code == 200 and download.headers['content-type'] == 'application/octet-stream'
    assert download.headers['content-disposition'].split(';')[0] == 'attachment'
    assert download.headers['x-content-type-options'] == 'nosniff'
    assert ElementTree.fromstring(download.content).findtext('.//{*}g/{*}text') == 'Keep editable'
    assert not any(marker in download.content.lower() for marker in (b'script', b'onload', b'drop', b'href'))
