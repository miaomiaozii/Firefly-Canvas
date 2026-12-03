"""Run the real REST/MCP surface and undo for both #568 writes."""
import pytest

from tests.test_agent_node_batches_566 import batch, entities, owned_batch_node as owned
from tests.test_agent_plan_399 import env


@pytest.mark.parametrize('transport', ['external', 'hosted', 'pi'])
@pytest.mark.parametrize('tool', ['media.star', 'canvas.duplicate'])
def test_568_existing_actor_commits_and_undoes_once(batch, transport, tool):
    asset_id = batch.media(batch.project)
    batch.add(owned('image', type='smart-image', x=20, y=35, w=280, h=220,
                    images=[{'asset_id': asset_id}], prompt='Draw [literal]+'))
    initial = batch.canvas()
    args = ({'items': [{'node_id': 'image', 'asset_id': asset_id, 'starred': True}]}
            if tool == 'media.star' else
            {'node_ids': ['image'], 'dx': 400, 'dy': 0, 'with_results': True,
             'prompt_replace': [{'from': '[literal]+', 'to': '$replacement'}]})
    result = batch.call(tool, args, transport=transport)
    assert result.get('op_id'), result
    saved = batch.canvas()
    assert saved['revision'] == initial['revision'] + 1
    before, _ = entities(initial)
    after, _ = entities(saved)
    if tool == 'media.star':
        assert after['image']['images'][0]['marked'] is True
        assert after['image']['curated'] is True
        assert set(after) == set(before)
    else:
        clone, = after.keys() - before.keys()
        assert after['image'] == before['image']
        assert after[clone]['x'] == 420 and after[clone]['y'] == 35
        assert after[clone]['prompt'] == 'Draw $replacement'
        assert after[clone]['images'][0]['asset_id'] == asset_id
        assert 'marked' not in after[clone]['images'][0]
        assert after[clone]['agentNodeId'] == 'actor'
    assert batch.events.empty()
    operation, = batch.ops()
    assert operation['op_id'] == result['op_id']
    batch.undo(operation['op_id'])
    assert entities(batch.canvas()) == entities(initial)


@pytest.mark.parametrize(('tool', 'args'), [
    ('media.star', {'items': [{'node_id': 'image', 'asset_id': 'not-in-canvas', 'starred': True}]}),
    ('canvas.duplicate', {'node_ids': ['image']}),
])
def test_568_unbound_external_does_not_write_a_carrier(batch, tool, args):
    batch.add(owned('image', type='smart-image'))
    initial = batch.canvas()
    result = batch.call(tool, args, node=None)
    assert result.get('code') == 'INVALID_ARGUMENT', result
    assert 'existing Agent binding' in result['message'], result
    assert batch.canvas() == initial and batch.ops() == [] and batch.events.empty()
