"""#681: a single UPSCALE step through the project API, native provider and durable Store."""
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


@pytest.mark.parametrize('tier, gateway', [(2, False), (4, True)], ids=['2k-inline', '4k-retrieved'])
def test_681_native_upscale_task(request, monkeypatch, tier, gateway):
    # 小图按倍数放大；实际像素不等于请求的计费档位。
    monkeypatch.setattr(edits, '_png_590', lambda color: _png_698((64, 64), color))
    monkeypatch.setattr(origin, '_png_698', lambda size, color: _png_698((64, 64), color))
    output = io.BytesIO()
    Image.new('RGB', (64 * tier, 64 * tier), 'orange').save(output, 'JPEG')
    monkeypatch.setattr(native, '_LAYERS', ('upscaled.jpg',))
    monkeypatch.setattr(native, '_layer_bytes', lambda: [output.getvalue()])
    h = request.getfixturevalue('nb3_720')
    url = f'/api/project-library/{h.pid}/image-generation-tasks'
    source = h.reference['asset_id']

    def submit(k):
        side = 1024 * k
        return h.client.post(url, json={
            'prompt': f'AI 放大 · {k}K', 'routing_mode': 'manual', 'provider_id': edits._PROVIDER,
            'model': native._MODEL, 'n': 1, 'aspect_ratio': '1:1', 'size': f'{side}x{side}', 'resolution': f'{k}k',
            'image_parameters': {'upscale': {'target': f'{k}k'}}, 'reference_asset_ids': [source],
            'result_node_id': 'result', 'base_revision': h.revision,
        })

    if gateway:
        h.post_reply = native._gateway_timeout
        invalid = submit(8)
        if invalid.status_code == 202:
            h.task_id = invalid.json()['task_id']
            h.forget_browser_worker()
        assert invalid.status_code in (400, 422) and not h.calls, invalid.text
    response = submit(tier)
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
    assert 'tools' not in body and 'systemInstruction' not in body
    assert body['generationConfig']['imageConfig'] == {'task': 'UPSCALE', 'imageSize': f'{tier}K'}
    content, = body['contents']
    assert content['parts'] == [{'inlineData': {'mimeType': 'image/png', 'data': native._b64(h.reference_bytes)}}]
    assert h.queries == ([('task', native._client_task_id(h))] if gateway else [])
    with h.reopen() as reader:
        row = h.history_entry(reader)
        assert row['request_payload']['image_parameters']['upscale'] == {'target': f'{tier}k'}
        assert reader.find_canvas_node(h.pid, 'source')['images'][0]['asset_id'] == source
        result, = reader.find_canvas_node(h.pid, 'result')['images']
        archived, = row['outputs']
        assert result['asset_id'] == archived['asset_id'] != source
        assert Path(reader.media_record(h.pid, result['asset_id'])['path']).read_bytes() == output.getvalue()
