"""#273: use the real project adapter and the #545 offline provider, not a byte-only edit stub."""
import asyncio
import json
from urllib.parse import urlencode

import pytest
from starlette.requests import Request

import main  # noqa: F401 — #273：路由加载时绑定应用模块。
from app.routers import api_agent_tools, api_mcp
from app.services.agent_ops_undo import undo_ops
from tests.image_test_support import open_canvas_asset
from tests.test_local_edit_safety_545 import local_edit_545


@pytest.mark.parametrize('action, args', [
    ('edit_erase', {'rect': {'x': 2, 'y': 1, 'width': 6, 'height': 6}, 'prompt': 'erase the cup'}),
    ('edit_outpaint', {'outpaint_size': {'width': 16, 'height': 16}, 'offset': {'x': 2, 'y': 4}, 'fill': True}),
])
def test_273_confirmed_paid_edit(local_edit_545, monkeypatch, action, args):
    h = local_edit_545
    tool = 'canvas.' + action
    args = dict(args, node_id='source')
    confirmations = []

    async def decide(project, actor, name, params, message, timeout):
        assert (project, actor, name, params) == (h.project, 'actor', tool, args)
        assert not h.calls
        confirmations.append(message)
        return {'approved': True}

    if action == 'edit_erase':
        monkeypatch.setattr(api_agent_tools, 'request_confirmation_core', decide)
        response = h.client.post(f'/api/projects/{h.project}/canvas/{action}?agent_node_id=actor',
                                 headers={'x-agent-project': h.project}, json=args)
        assert response.status_code == 200, response.text
        result = response.json()
    else:
        monkeypatch.setattr(api_mcp, 'request_confirmation_core', decide)
        monkeypatch.setattr(api_mcp, 'resolve_project', lambda project: project)
        query = urlencode({'project': h.project, 'node': 'actor', 'turn_id': 'turn'})
        request = Request({'type': 'http', 'method': 'POST', 'path': '/api/mcp',
                           'query_string': query.encode(), 'headers': []})
        payload = {'params': {'name': tool, 'arguments': args}}
        response = asyncio.run(api_mcp._tools_call(payload, 1, 'session', request))
        reply = json.loads(response.body)['result']
        assert not reply['isError'], reply
        result = json.loads(reply['content'][0]['text'])

    assert h.posts == 1
    assert len(confirmations) == 1 and '付费' in confirmations[0]
    assert result['original_asset_id'] == h.original
    node = next(n for n in h.canvas()['nodes'] if n['id'] == 'source')
    assert node['images'][0]['asset_id'] == result['asset_id']
    image = open_canvas_asset(h.store, h.project, result['asset_id']).convert('RGB')
    if action == 'edit_erase':
        assert image.size == (12, 8)
        assert image.getpixel((0, 0)) == (0, 0, 0)
        assert image.getpixel((2, 1)) == (255, 0, 0)
    else:
        assert node['outpaintSize'] == result['outpaint_size'] == {'width': 16, 'height': 16, 'aspectRatio': '1:1'}
        assert image.size == (16, 16)
        for y in range(16):
            for x in range(16):
                original = 2 <= x < 14 and 4 <= y < 12
                assert image.getpixel((x, y)) == ((0, 0, 0) if original else (255, 0, 0))
    undo = undo_ops(h.store, h.project, op_id=result['op_id'])
    assert undo['status'] == 'reverted' and undo['irreversible_effects']
