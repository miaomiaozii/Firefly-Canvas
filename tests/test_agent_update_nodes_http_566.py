"""HTTP/MCP end-to-end checks for atomic node updates (#566)."""
import pytest

from tests.test_agent_node_batches_566 import batch, entities, owned_batch_node as owned
from tests.test_agent_plan_399 import env


@pytest.mark.parametrize('transport', ['external', 'hosted', 'pi'])
def test_update_multiple_owned_in_one_revision_and_returns_prev(batch, transport):
    batch.add(owned('first'), owned('second', text='another old prompt'))
    before = batch.canvas()
    result = batch.call('canvas.update_nodes', {'updates': [
        {'node_id': 'second', 'title': 'SKU 02', 'x': 17}, {'node_id': 'first', 'title': 'SKU 01'},
    ]}, transport=transport)
    assert result.get('updates') == [
        {'node_id': 'second', 'prev': {'title': 'second', 'x': None}},
        {'node_id': 'first', 'prev': {'title': 'first'}},
    ], result
    assert batch.canvas()['revision'] == before['revision'] + 1
    assert batch.events.empty()
    operation, = batch.ops()
    assert operation['op_id'] == result['op_id']
    batch.undo(operation['op_id'])
    assert entities(batch.canvas()) == entities(before)


@pytest.mark.parametrize('decision', ['approve', 'reject', 'membership-change'])
def test_group_prompt_update_is_one_bound_decision(batch, decision, monkeypatch):
    import main

    monkeypatch.setattr(main, 'load_api_providers', lambda *, read_only: [{
        'id': 'fixture-image', 'image_models': ['offline'], 'base_url': 'https://fixture-566.invalid',
    }])
    monkeypatch.setattr(main, 'provider_env_key_value',
                        lambda provider_id: 'synthetic-key' if provider_id == 'fixture-image' else '')
    batch.add(owned('frame', type='smart-group', items=['second', 'first'], layoutFrame=True),
              owned('first', type='smart-image', prompt='saved one', promptDraftText='draft one',
                    promptDraftHtml='draft one', runSettings={'count': 1}),
              owned('second', type='smart-image', prompt='saved two', promptDraftText='draft two'))
    initial = batch.canvas()
    result = batch.call('canvas.update_nodes', {
        'group_id': 'frame', 'patch': {'prompt': 'Signed <text>\nnext', 'runSettings': {'model': 'offline'}},
    }, transport='pi')
    assert result.get('code') == 'CONFIRM_PENDING', result
    event = batch.events.get(timeout=3)
    assert event['target_node_ids'] == ['second', 'first']
    assert all(text in event['message'] for text in ('saved one', 'draft one', 'saved two', 'draft two', 'Signed'))
    assert batch.canvas() == initial and batch.ops() == []
    if decision == 'membership-change':
        frame = entities(initial)[0]['frame']
        batch.add({**frame, 'items': ['first']})
    before_decision = batch.canvas()
    batch.confirm(event['confirm_id'], approved=decision != 'reject')
    assert batch.events.empty()
    if decision != 'approve':
        assert batch.canvas() == before_decision and batch.ops() == []
        return
    saved = batch.canvas()
    assert saved['revision'] == initial['revision'] + 1
    nodes, _ = entities(saved)
    for node_id in ('first', 'second'):
        assert nodes[node_id]['prompt'] == nodes[node_id]['promptDraftText'] == 'Signed <text>\nnext'
        assert nodes[node_id]['promptDraftHtml'] == 'Signed &lt;text&gt;<br>next'
        assert nodes[node_id]['runSettings']['routingMode'] == 'manual'
    assert nodes['first']['runSettings']['count'] == 1
    operation, = batch.ops()
    batch.undo(operation['op_id'])
    assert entities(batch.canvas()) == entities(initial)


@pytest.mark.parametrize('params', [
    {'updates': []}, {'updates': [{'node_id': str(i), 'x': 0} for i in range(201)]},
    {'group_id': 'frame', 'patch': {'status': 'hidden'}},
    {'group_id': 'frame', 'patch': {'title': 'X'}, 'updates': [{'node_id': 'first', 'title': 'X'}]},
])
def test_update_selector_bounds_and_hidden_fields_reject_without_mutation(batch, params):
    batch.add(owned('first'), owned('frame', type='smart-group', items=['first'], layoutFrame=True))
    initial = batch.canvas()
    result = batch.call('canvas.update_nodes', params)
    assert result.get('code') == 'INVALID_ARGUMENT', result
    assert batch.canvas() == initial and batch.ops() == [] and batch.events.empty()


def test_unbound_external_update_does_not_write_carrier_or_nodes(batch):
    batch.add(owned('first'))
    initial = batch.canvas()
    result = batch.call('canvas.update_nodes', {'updates': [{'node_id': 'first', 'title': 'Changed'}]}, node=None)
    assert result.get('code') == 'INVALID_ARGUMENT', result
    assert batch.canvas() == initial and batch.ops() == []


@pytest.mark.parametrize('updates', [
    [{'node_id': 'first', 'title': 'SKU 01'}, {'node_id': 'first', 'x': 12}],
    [{'node_id': 'first', 'title': 'SKU 01'}, {'node_id': 'second'}],
    [{'node_id': 'first', 'title': 'SKU 01'}, {'node_id': 'second', 'agentNodeId': 'actor'}],
])
def test_invalid_update_is_atomic(batch, updates):
    batch.add(owned('first'), owned('second'))
    before = batch.canvas()
    result = batch.call('canvas.update_nodes', {'updates': updates})
    assert result['code'] == 'INVALID_ARGUMENT', result
    assert batch.canvas() == before and batch.ops() == [] and batch.events.empty()


@pytest.mark.parametrize('protection', [
    {'createdBy': 'user'}, {'agentNodeId': 'other'}, {'locked': True}, {'userTouchedAt': 0},
])
def test_protected_target_requires_one_confirmation_in_autonomous(batch, protection):
    batch.add(owned('first'), owned('second', **protection))
    before = batch.canvas()
    result = batch.call('canvas.update_nodes', {'updates': [
        {'node_id': 'first', 'title': 'SKU 01'}, {'node_id': 'second', 'title': 'SKU 02'},
    ]})
    assert result.get('code') == 'CONFIRM_PENDING', result
    event = batch.events.get(timeout=3)
    assert event['target_node_ids'] == ['first', 'second']
    assert all(fragment in event['message'] for fragment in ('2', '1', 'title', 'SKU 01', 'SKU 02'))
    assert batch.canvas() == before and batch.ops() == []
    batch.confirm(event['confirm_id'])
    updated, _ = entities(batch.canvas())
    assert [updated[node_id]['title'] for node_id in ('first', 'second')] == ['SKU 01', 'SKU 02']
    assert batch.canvas()['revision'] == before['revision'] + 1
    assert len(batch.ops()) == 1 and batch.events.empty()


def test_owned_prompt_batch_requires_confirmation_and_cannot_change_under_approval(batch):
    batch.add(owned('first'), owned('second'))
    before = batch.canvas()
    result = batch.call('canvas.update_nodes', {'updates': [
        {'node_id': 'first', 'text': 'new prompt'}, {'node_id': 'second', 'title': 'also change'},
    ]})
    assert result.get('code') == 'CONFIRM_PENDING', result
    event = batch.events.get(timeout=3)
    assert batch.canvas() == before
    batch.add({**entities(before)[0]['second'], 'title': 'human meanwhile'})
    changed = batch.canvas()
    batch.confirm(event['confirm_id'])
    assert batch.canvas() == changed and batch.ops() == []
    assert any(getattr(task.exception(), 'detail', {}).get('code') == 'CONFIRM_STALE'
               for task in batch.tasks if task.done() and not task.cancelled())
