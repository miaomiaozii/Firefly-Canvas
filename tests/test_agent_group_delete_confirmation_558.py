"""Real REST and MCP confirmation messages for group deletion (#558)."""
from concurrent.futures import ThreadPoolExecutor

import pytest

from tests.test_agent_batch_400 import confirm, fx


@pytest.mark.parametrize('transport', ['rest', 'mcp'])
@pytest.mark.parametrize('shape', ['images-and-members', 'images-only', 'members-only', 'empty', 'ordinary'])
def test_group_delete_confirmation_discloses_contents_558(fx, transport, shape):
    target = 'target-558'
    image_count = 2 if shape in ('images-and-members', 'images-only') else 0
    member_count = 2 if shape in ('images-and-members', 'members-only') else 0
    node = {'id': target, 'type': 'smart-prompt' if shape == 'ordinary' else 'smart-group',
            'title': '删除确认目标'}
    if shape != 'ordinary':
        node.update(images=[{'asset_id': asset} for asset in fx.ids[:image_count]],
                    items=['a', 'b'][:member_count])
    fx.store.apply_mutations(fx.pid, [{'op': 'upsert_node', 'node': node}],
                             base_revision=fx.store.canvas(fx.pid)['revision'])
    before = fx.store.canvas(fx.pid)

    def request_deletion():
        if transport == 'rest':
            return fx.client.delete(f'/api/projects/{fx.pid}/canvas/nodes/{target}',
                                    params={'agent_node_id': 'actor'}, headers={'X-Agent-Project': fx.pid})
        return fx.client.post('/api/mcp', params={'project': fx.pid, 'node': 'actor', 'caller': 'hosted'},
                              headers={'Mcp-Session-Id': 'group-delete-confirmation-558'}, json={
                                  'jsonrpc': '2.0', 'id': 558, 'method': 'tools/call',
                                  'params': {'name': 'canvas.delete_node', 'arguments': {'node_id': target}},
                              })

    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(request_deletion)
        event = fx.events.get(timeout=5)
        confirm(fx, event, approved=False)
        response = pending.result(timeout=5)
    assert event['type'] == 'confirm' and event['target_node_ids'] == [target]
    if shape == 'ordinary':
        assert event['message'] == f'删除画布节点 {target}'
    elif image_count or member_count:
        assert f'内含 {image_count} 张图、{member_count} 个成员' in event['message']
    else:
        assert target in event['message']
        assert '内含' not in event['message']
    if transport == 'rest':
        assert response.status_code == 409, response.text
        assert response.json()['detail']['code'] == 'CONFIRM_REJECTED'
    else:
        assert response.status_code == 200, response.text
        assert response.json()['result']['isError'] is True
    assert fx.store.canvas(fx.pid) == before
    assert fx.calls.empty()
