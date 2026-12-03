"""Exercise batch node tools through the real MCP/REST, Store and undo paths (#566)."""
import json
from copy import deepcopy
from queue import Queue
from unittest.mock import AsyncMock

import pytest

import main
from app.routers import api_agent_tools as tools
from tests.test_agent_plan_399 import env, png
from tests.test_agent_plan_apply_484 import drain, track_lifetime


class NodeBatchClient:
    def __init__(self, environment, monkeypatch):
        self.client, self.store, self.host, (self.project, self.foreign) = environment
        self.events = Queue()
        self.pending = []
        self.tasks = track_lifetime(monkeypatch)
        self.session = self.client.portal.call(self.host.get_or_create_session, self.project, "actor")
        self.session.autonomy = "autonomous"

        async def observe(_session, event):
            if event['type'] == 'confirm':
                self.pending.append(event['confirm_id'])
                self.events.put(deepcopy(event))

        self.session.event_handlers.append(observe)
        monkeypatch.setattr(tools, 'AGENT_WRITE_CONFIRM_TIMEOUT_SECONDS', 0)
        self.paid = AsyncMock(side_effect=AssertionError('node tools must never execute generation'))
        monkeypatch.setattr(main, 'generate_ai_image', self.paid)
        monkeypatch.setattr('app.services.generation.execute_canvas_video', self.paid)

    def call(self, tool, args, *, transport='external', node='actor'):
        if transport == 'pi':
            headers = {'X-Agent-Project': self.project}
            if tool == 'models.list':
                response = self.client.get(f'/api/projects/{self.project}/agent/models', headers=headers)
            elif tool == 'canvas.create_node':
                body = args if 'nodes' in args else {'node': args}
                response = self.client.post(f'/api/projects/{self.project}/canvas/nodes',
                                            headers=headers, json={**body, 'agent_node_id': 'actor'})
            elif tool == 'canvas.update_node':
                node_id = args['node_id']
                response = self.client.patch(f'/api/projects/{self.project}/canvas/nodes/{node_id}',
                                             headers=headers, params={'agent_node_id': 'actor'},
                                             json={key: value for key, value in args.items() if key != 'node_id'})
            else:
                path = {'canvas.duplicate': '/canvas/duplicate', 'media.star': '/media/star'}.get(tool, '/canvas/update_nodes')
                response = self.client.post(f'/api/projects/{self.project}{path}',
                                            headers=headers, params={'agent_node_id': 'actor'}, json=args)
            return response.json().get('detail', response.json())
        params = {'project': self.project, 'caller': transport}
        if node is not None:
            params['node'] = node
        if transport == 'hosted':
            self.session._current_turn_id = 'hosted-node-batch-566'
            self.session._last_user_turn_id = 'hosted-node-batch-566'
        response = self.client.post('/api/mcp', params=params, json={
            'jsonrpc': '2.0', 'id': 566, 'method': 'tools/call',
            'params': {'name': tool, 'arguments': args},
        })
        assert response.status_code == 200, response.text
        result = response.json()['result']
        if result['isError']:
            return result['structuredContent']
        return json.loads(result['content'][0]['text'])

    def confirm(self, confirm_id, approved=True):
        response = self.client.post(f'/api/projects/{self.project}/agent-nodes/actor/confirm', json={
            'confirm_id': confirm_id, 'approved': approved,
        })
        assert response.status_code == 200, response.text
        if confirm_id in self.pending:
            self.pending.remove(confirm_id)
        drain(self.client, self.tasks)

    def add(self, *nodes):
        self.store.apply_mutations(self.project, [{'op': 'upsert_node', 'node': node} for node in nodes],
                                   base_revision=self.canvas()['revision'])

    def canvas(self):
        return self.store.canvas(self.project)

    def ops(self):
        response = self.client.get(f'/api/projects/{self.project}/ops')
        assert response.status_code == 200, response.text
        return response.json()['operations']

    def undo(self, op_id):
        response = self.client.post(f'/api/projects/{self.project}/ops/undo',
                                    headers={'X-Agent-Project': self.project}, json={'op_id': op_id})
        assert response.status_code == 200, response.text
        assert response.json()['status'] == 'reverted'

    def media(self, project):
        return self.store.import_media(project, png(), 'reference.png', 'image/png')['asset_id']


@pytest.fixture
def batch(env, monkeypatch):
    http = NodeBatchClient(env, monkeypatch)
    try:
        yield http
    finally:
        for pending in tuple(http.pending):
            http.confirm(pending, False)
        assert http.paid.await_count == 0


def owned_batch_node(node_id, **fields):
    return {'id': node_id, 'type': 'smart-prompt', 'createdBy': 'agent', 'agentNodeId': 'actor',
            'title': node_id, 'text': 'original', **fields}


def entities(canvas):
    return {node['id']: node for node in canvas['nodes']}, canvas['connections']


def test_create_item_50_bad_is_indexed_and_does_not_write(batch):
    before = batch.canvas()
    result = batch.call('canvas.create_node', {'nodes': [
        *({'type': 'smart-prompt', 'title': str(i)} for i in range(49)),
        {'type': 'smart-image', 'runSettings': {'count': 0}},
    ]})
    assert result['code'] == 'INVALID_ARGUMENT', result
    assert result.get('details', {}).get('index') == 49, result
    assert 'runSettings' in result.get('details', {}).get('field', ''), result
    assert batch.canvas() == before and batch.ops() == []


def test_create_single_uses_saved_setting_merge_and_keeps_old_receipt(batch, monkeypatch):
    monkeypatch.setattr(main, 'load_api_providers', lambda *, read_only: [{
        'id': 'fixture-image', 'image_models': ['offline-model'], 'base_url': 'https://fixture-566.invalid',
    }])
    monkeypatch.setattr(main, 'provider_env_key_value', lambda provider_id: 'synthetic-key' if provider_id == 'fixture-image' else '')
    result = batch.call('canvas.create_node', {
        'type': 'smart-image', 'x': 100, 'y': 120, 'w': 360, 'h': 300,
        'runSettings': {'model': 'offline-model', 'count': 2},
    })
    assert {key: result[key] for key in ('x', 'y', 'w', 'h')} == {'x': 100, 'y': 120, 'w': 360, 'h': 300}
    node = batch.store.find_canvas_node(batch.project, result['node_id'])
    assert node['runSettings'] == {'model': 'offline-model', 'count': 2, 'routingMode': 'manual'}
    assert result['success'] and len(batch.ops()) == 1


@pytest.mark.parametrize('carrier', ['external', 'hosted', 'pi'])
def test_567_model_selection_is_validated_before_any_node_tool_write(batch, carrier, monkeypatch):
    monkeypatch.setattr(main, 'load_api_providers', lambda *, read_only: [{
        'id': 'fixture-image', 'image_models': ['offline-model'], 'base_url': 'https://fixture-567.invalid',
    }])
    monkeypatch.setattr(main, 'provider_env_key_value', lambda provider_id: 'synthetic-key' if provider_id == 'fixture-image' else '')
    run_settings = {'provider_id': 'fixture-image', 'model': 'offline-model'}
    valid = batch.call('canvas.create_node', {'type': 'smart-image', 'runSettings': run_settings}, transport=carrier)
    assert valid['success'], valid
    node_id = valid['node_id']
    before = batch.canvas()
    before_ops = batch.ops()
    invalid = {**run_settings, 'model': 'offline-modell'}
    errors = [
        batch.call('canvas.create_node', {'type': 'smart-image', 'runSettings': invalid}, transport=carrier),
        batch.call('canvas.update_nodes', {'updates': [
            {'node_id': node_id, 'title': 'not committed', 'runSettings': invalid},
        ]}, transport=carrier),
    ]
    if carrier == 'pi':
        response = batch.client.patch(f'/api/projects/{batch.project}/canvas/nodes/{node_id}',
                                      headers={'X-Agent-Project': batch.project}, params={'agent_node_id': 'actor'},
                                      json={'runSettings': invalid})
        assert response.status_code == 400, response.text
        errors.append(response.json()['detail'])
    for conflict in errors:
        assert conflict['code'] == 'INVALID_ARGUMENT', conflict
        assert conflict['details']['near_matches'] == [run_settings], conflict
    assert batch.canvas() == before and batch.ops() == before_ops


@pytest.mark.parametrize('carrier', ['external', 'hosted', 'pi'])
@pytest.mark.parametrize('operation, selection', [
    ('models.list', None),
    ('canvas.create_node', 'fixture-gemini'), ('canvas.create_node', 'fixture-ordinary'),
    ('canvas.update_node', 'fixture-gemini'), ('canvas.update_node', 'fixture-ordinary'),
])
def test_567_mixed_gemini_catalog_remains_available_across_transports(batch, monkeypatch, carrier, operation, selection):
    from app.core import effective_protocol

    models = {'fixture-gemini': 'gemini-3-pro-image', 'fixture-ordinary': 'gpt-image-2'}
    rows = [
        {'id': provider_id, 'image_models': [model], 'base_url': f'https://{provider_id}.invalid/v1',
         'model_protocols': {model: 'gemini'} if provider_id == 'fixture-gemini' else {}}
        for provider_id, model in models.items()
    ]
    assert [effective_protocol(row, row['image_models'][0]) for row in rows] == ['gemini', 'openai']
    monkeypatch.setattr(main, 'load_api_providers', lambda *, read_only: rows)
    key = 'catalog-only-fake-key-567'
    monkeypatch.setattr(main, 'provider_env_key_value', lambda provider_id: key if provider_id in models else '')

    if operation == 'models.list':
        previous = batch.canvas()
        result = batch.call(operation, {}, transport=carrier)
        assert [(row['provider_id'], row['model']) for row in result.get('models', [])] == list(models.items()), result
        assert key not in json.dumps(result) and '.invalid' not in json.dumps(result)
        assert batch.canvas() == previous and batch.ops() == []
        return

    settings = {'provider_id': selection, 'model': models[selection]}
    if operation == 'canvas.create_node':
        before = batch.canvas()['revision']
        result = batch.call(operation, {'type': 'smart-image', 'runSettings': settings}, transport=carrier)
        assert result.get('success') is True, result
        node_id = result['node_id']
    else:
        node_id = 'change-selection'
        existing = next(provider_id for provider_id in models if provider_id != selection)
        batch.add(owned_batch_node(node_id, type='smart-image', runSettings={
            'provider_id': existing, 'model': models[existing], 'count': 2, 'routingMode': 'manual',
        }))
        before = batch.canvas()['revision']
        result = batch.call(operation, {'node_id': node_id, 'runSettings': settings}, transport=carrier)
        assert 'prev' in result, result
    saved = batch.store.find_canvas_node(batch.project, node_id)['runSettings']
    assert {field: saved[field] for field in settings} == settings
    assert saved['routingMode'] == 'manual'
    if operation == 'canvas.update_node':
        assert saved['count'] == 2
    assert batch.canvas()['revision'] == before + 1
    assert batch.events.empty() and len(batch.ops()) == 1


@pytest.mark.parametrize('carrier', ['external', 'hosted', 'pi'])
def test_batch_create_refs_and_group_are_one_undoable_commit(batch, carrier):
    batch.add(owned_batch_node('frame', type='smart-group', x=10, y=20, w=840, h=400, items=[], layoutFrame=True))
    initial = batch.canvas()
    result = batch.call('canvas.create_node', {'nodes': [
        {'type': 'smart-image', 'key': 'output', 'group_id': 'frame',
         'refs': [{'source': {'key': 'prompt'}}], 'runSettings': {'count': 2}},
        {'type': 'smart-prompt', 'key': 'prompt', 'text': 'Synthetic reference prompt', 'group_id': 'frame'},
    ]}, transport=carrier)
    receipt = result.get('nodes')
    assert receipt and [row['key'] for row in receipt] == ['output', 'prompt'], result
    image, prompt = (row['node_id'] for row in receipt)
    assert len({image, prompt}) == 2
    saved = batch.canvas()
    nodes, edges = entities(saved)
    assert saved['revision'] == initial['revision'] + 1
    assert nodes['frame']['items'] == [image, prompt]
    assert nodes[image]['runSettings']['count'] == 2
    assert nodes[prompt]['text'] == 'Synthetic reference prompt'
    edge, = edges
    assert (edge['from'], edge['to'], edge['kind']) == (prompt, image, 'input')
    assert batch.events.empty()
    operation, = batch.ops()
    assert operation['op_id'] == result['op_id']
    batch.undo(operation['op_id'])
    assert entities(batch.canvas()) == entities(initial)


def test_cross_project_reference_does_not_create_any_cards(batch):
    foreign_asset = batch.media(batch.foreign)
    before = batch.canvas()
    result = batch.call('canvas.create_node', {'nodes': [
        {'type': 'smart-prompt'},
        {'type': 'smart-image', 'refs': [{'source': {'asset_id': foreign_asset}}]},
    ]})
    assert result['code'] == 'REF_NOT_IN_PROJECT', result
    assert result['details']['index'] == 1 and result['details']['field'].startswith('refs'), result
    assert batch.canvas() == before and batch.ops() == []


def test_batch_create_existing_asset_preserves_roles_and_single_inverse(batch):
    asset = batch.media(batch.project)
    initial = batch.canvas()
    receipt = batch.call('canvas.create_node', {'nodes': [
        {'type': 'smart-image', 'key': 'first', 'refs': [{'source': {'asset_id': asset}, 'role': 'product'}]},
        {'type': 'smart-image', 'key': 'second',
         'refs': [{'source': {'asset_id': asset}, 'role': 'detail', 'enabled': False}]},
    ]})
    assert receipt.get('success'), receipt
    nodes, edges = entities(batch.canvas())
    first, second = (row['node_id'] for row in receipt['nodes'])
    assert [(edge['to'], edge['asset_id'], edge['role'], edge['enabled']) for edge in edges] == [
        (first, asset, 'product', True), (second, asset, 'detail', False),
    ]
    assert nodes[first]['reference_asset_ids'] == [asset] and nodes[second].get('reference_asset_ids', []) == []
    assert batch.canvas()['revision'] == initial['revision'] + 1
    operation, = batch.ops()
    assert operation['op_id'] == receipt['op_id']
    batch.undo(operation['op_id'])
    assert entities(batch.canvas()) == entities(initial)
    assert batch.store.media_record(batch.project, asset)['asset_id'] == asset


@pytest.mark.parametrize('decision', ['approve', 'reject', 'stale'])
def test_batch_create_protected_group_waits_for_exact_approval(batch, decision):
    batch.add(owned_batch_node('frame', type='smart-group', createdBy='user', x=10, y=20, w=840, h=400,
                    items=[], layoutFrame=True))
    initial = batch.canvas()
    receipt = batch.call('canvas.create_node', {'nodes': [
        {'type': 'smart-prompt', 'title': 'First', 'group_id': 'frame'},
        {'type': 'smart-image', 'title': 'Second', 'group_id': 'frame'},
    ]})
    assert receipt.get('code') == 'CONFIRM_PENDING', receipt
    event = batch.events.get(timeout=3)
    assert 'frame' in event['target_node_ids']
    assert batch.canvas() == initial and batch.ops() == []
    if decision == 'stale':
        batch.add({**entities(initial)[0]['frame'], 'title': 'Independently changed'})
    before_decision = batch.canvas()
    batch.confirm(event['confirm_id'], approved=decision != 'reject')
    if decision == 'approve':
        nodes, _ = entities(batch.canvas())
        assert [nodes[node_id]['title'] for node_id in nodes['frame']['items']] == ['First', 'Second']
        assert batch.canvas()['revision'] == initial['revision'] + 1
        operation, = batch.ops()
        batch.undo(operation['op_id'])
        assert entities(batch.canvas()) == entities(initial)
    else:
        assert batch.canvas() == before_decision and batch.ops() == []
    assert batch.events.empty()


def test_unbound_external_create_does_not_write_carrier_or_cards(batch):
    initial = batch.canvas()
    result = batch.call('canvas.create_node', {'nodes': [{'type': 'smart-image'}]}, node=None)
    assert result['code'] == 'INVALID_ARGUMENT', result
    assert batch.canvas() == initial and batch.ops() == []
