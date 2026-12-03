"""Exercise duplicate's single journalled Store write and its paid-task boundary (#568)."""
import asyncio
from copy import deepcopy
import json
from threading import Event
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

import main
from app.routers import api_agent_tools
from app.services import agent_ops_undo
from app.services.agent_canvas_duplicate import duplicate_canvas_core
from app.services.agent_ops_context import agent_ops_scope
from app.services.agent_ops_store import get_operation
from app.services.canvas_image_refs import ReferenceGraph
from firefly_opsdb import OpsDb
from firefly_projects import ProjectStore
from tests.test_agent_plan_399 import png
from tests.test_project_paid_image_recovery_543 import PaidImageHarness


@pytest.fixture
def duplicate_568_store(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path / 'private-projects', snapshot_delay=0)
    monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', store)
    monkeypatch.setattr(api_agent_tools, '_JOURNALED_TOOLS', api_agent_tools._JOURNALED_TOOLS | {'canvas.duplicate'})
    monkeypatch.setattr(api_agent_tools, '_broadcast_canvas_updated', AsyncMock())
    paid = AsyncMock(side_effect=AssertionError('canvas.duplicate must not generate'))
    monkeypatch.setattr(main, 'generate_ai_image', paid)
    monkeypatch.setattr('app.services.generation.execute_canvas_video', paid)
    project = store.create_project('duplicate fixture')['id']
    store.apply_mutations(project, [{'op': 'upsert_node', 'node': {'id': 'actor', 'type': 'smart-agent'}}], base_revision=0)
    try:
        yield store, project
    finally:
        store.close()
        paid.assert_not_awaited()


def _duplicate_568_seed(store, project, nodes=(), edges=()):
    store.apply_mutations(project, [*({'op': 'upsert_node', 'node': node} for node in nodes),
                                   *({'op': 'upsert_edge', 'edge': edge} for edge in edges)],
                          base_revision=store.canvas(project)['revision'])
    store.flush(project)


async def _duplicate_568_call(project, args, *, actor='actor', tool='canvas.duplicate', context_project=None):
    with agent_ops_scope(project_id=context_project or project, agent_node_id=actor,
                         tool=tool, turn_id='dup-568-turn', args=args):
        return await duplicate_canvas_core(project, args)


@pytest.mark.anyio
@pytest.mark.parametrize('anyio_backend', ['asyncio'])
async def test_duplicate_568_clones_frame_wiring_and_literal_prompt_in_one_reversible_operation(duplicate_568_store):
    store, project = duplicate_568_store
    nodes = [
        {'id': 'frame', 'type': 'smart-group', 'layoutFrame': True, 'items': ['words', 'image'],
         'x': 50, 'y': 50, 'w': 770, 'h': 400},
        {'id': 'words', 'type': 'smart-prompt', 'x': 70, 'y': 95, 'w': 316, 'h': 240,
         'text': 'SKU.* raw', 'prompt': 'stale', 'userTouchedAt': 15, 'promptEditedByUser': True},
        {'id': 'image', 'type': 'smart-image', 'x': 410, 'y': 95, 'w': 300, 'h': 240,
         'prompt': 'old saved', 'promptDraftText': 'SKU.* <tag>', 'promptDraftHtml': '<em>stale</em>',
         'inputNodeIds': ['outer', 'words'], 'sourceNodeId': 'words',
         'runSettings': {'engine': 'api', 'provider_id': 'offline-snapshot', 'model': 'offline-model', 'count': 2}},
        {'id': 'outer', 'type': 'smart-prompt', 'x': -100, 'y': 600, 'text': 'source'},
        {'id': 'target', 'type': 'smart-image', 'x': 1500, 'y': -50, 'w': 456, 'h': 200,
         'inputNodeIds': ['image']},
    ]
    edges = [{'id': 'inside', 'from': 'words', 'to': 'image', 'kind': 'input'},
             {'id': 'incoming', 'from': 'outer', 'to': 'image', 'kind': 'input'},
             {'id': 'outgoing', 'from': 'image', 'to': 'target', 'kind': 'input'}]
    _duplicate_568_seed(store, project, nodes, edges)
    before = store.canvas(project)
    result = await _duplicate_568_call(project, {'group_id': 'frame', 'prompt_replace': [
        {'from': 'SKU.*', 'to': 'B\\1'}, {'from': '<tag>', 'to': '<safe>'},
    ]})
    assert result['success'] is True
    id_map = result['node_id_map']
    assert set(id_map) == {'frame', 'words', 'image'}
    assert len(set(id_map.values())) == 3 and set(id_map.values()).isdisjoint({n['id'] for n in before['nodes']})
    current = store.canvas(project)
    assert current['revision'] == before['revision'] + 1
    saved = {n['id']: n for n in current['nodes']}
    assert [saved[n['id']] for n in before['nodes']] == before['nodes']
    frame, words, image = (saved[id_map[key]] for key in ('frame', 'words', 'image'))
    assert frame['items'] == [words['id'], image['id']] and frame['layoutFrame'] is True
    assert frame['x'] > 1956 and frame['x'] - 50 == words['x'] - 70 == image['x'] - 410
    assert [frame['y'], words['y'], image['y']] == [50, 95, 95]
    assert words['text'] == words['prompt'] == 'B\\1 raw'
    assert image['prompt'] == image['promptDraftText'] == 'B\\1 <safe>'
    assert image['promptDraftHtml'] == 'B\\1 &lt;safe&gt;'
    assert image['runSettings'] == nodes[2]['runSettings']
    assert image['inputNodeIds'] == ['outer', words['id']] and image['sourceNodeId'] == words['id']
    for copy in (frame, words, image):
        assert copy['createdBy'] == 'agent' and copy['agentNodeId'] == 'actor'
        assert 'userTouchedAt' not in copy and 'promptEditedByUser' not in copy
    new_edges = current['connections'][len(before['connections']):]
    assert current['connections'][:len(before['connections'])] == before['connections']
    assert {(e['from'], e['to'], e['kind']) for e in new_edges} == {
        (words['id'], image['id'], 'input'), ('outer', image['id'], 'input')}
    assert len({edge['id'] for edge in current['connections']}) == 5
    recorded = get_operation(OpsDb(store.root), project, result['op_id'])
    assert recorded['tool'] == 'canvas.duplicate' and recorded['turn_id'] == 'dup-568-turn'
    assert set(recorded['touched_node_ids']) == set(result['touched_node_ids']) == set(id_map.values()) | {'outer'}
    undo = agent_ops_undo.undo_ops(store, project, op_id=result['op_id'])
    assert undo['reverted'] == [result['op_id']]
    restored = store.canvas(project)
    assert restored['nodes'] == before['nodes'] and restored['connections'] == before['connections']


@pytest.mark.anyio
@pytest.mark.parametrize('anyio_backend', ['asyncio'])
@pytest.mark.parametrize('args', [
    {}, {'node_ids': ['n'], 'group_id': 'frame'}, {'node_ids': []}, {'node_ids': ['n', 'n']},
    {'node_ids': ['n'] * 101}, {'node_ids': 'n'}, {'group_id': None}, {'node_ids': ['n'], 'dx': True},
    {'node_ids': ['n'], 'dy': '2'}, {'node_ids': ['n'], 'with_results': 1},
    {'node_ids': ['n'], 'prompt_replace': [{'from': '', 'to': 'x'}]},
    {'node_ids': ['n'], 'prompt_replace': [{'from': 'x', 'to': 'y', 'regex': True}]},
    {'node_ids': ['n'], 'replace_refs': []}, {'node_ids': ['n'], 'other': 1},
])
async def test_duplicate_568_invalid_arguments_are_atomic(duplicate_568_store, args):
    store, project = duplicate_568_store
    _duplicate_568_seed(store, project, nodes=[{'id': 'n', 'type': 'smart-prompt'}])
    before = store.canvas(project)
    with pytest.raises(HTTPException) as exc:
        await _duplicate_568_call(project, args)
    assert exc.value.detail['code'] == 'INVALID_ARGUMENT'
    assert store.canvas(project) == before


def _duplicate_568_media(store, project, color, name):
    return store.import_media(project, png(color), name, 'image/png')['asset_id']


def _duplicate_568_legacy_snapshot(store, project, node_id, fields):
    # Current mutation rules reject stale locator fields that can exist in old saved canvases.
    path = store.root / project / 'canvas.json'
    with store._lock:
        saved = json.loads(path.read_bytes())
        next(n for n in saved['nodes'] if n['id'] == node_id).update(fields)
        path.write_text(json.dumps(saved), encoding='utf-8')
        store._canvases.pop(project)


@pytest.mark.parametrize('saved_inputs', [['outer', None, 'words', ''], [None, '']])
def test_duplicate_568_skips_empty_legacy_input_slots(duplicate_568_store, saved_inputs):
    store, project = duplicate_568_store
    _duplicate_568_seed(store, project, nodes=[
        {'id': 'outer', 'type': 'smart-prompt'},
        {'id': 'words', 'type': 'smart-prompt'},
        {'id': 'image', 'type': 'smart-image'},
    ])
    _duplicate_568_legacy_snapshot(store, project, 'image', {'inputNodeIds': saved_inputs})
    before = store.canvas(project)
    assert next(n for n in before['nodes'] if n['id'] == 'image')['inputNodeIds'] == saved_inputs

    receipt = asyncio.run(_duplicate_568_call(project, {'node_ids': ['image', 'words']}))
    store.flush(project)
    saved = json.loads((store.root / project / 'canvas.json').read_bytes())
    node_map = receipt['node_id_map']
    new_image = next(n for n in saved['nodes'] if n['id'] == node_map['image'])
    assert new_image['inputNodeIds'] == (['outer', node_map['words']] if 'outer' in saved_inputs else [])
    assert [n for n in saved['nodes'] if n['id'] not in node_map.values()] == before['nodes']


@pytest.mark.parametrize('saved_inputs', [[None, 'outer', '', 'outer'], ['', 'image', None], [None, False], 'outer'])
def test_duplicate_568_preserves_input_identity_validation(duplicate_568_store, saved_inputs):
    store, project = duplicate_568_store
    _duplicate_568_seed(store, project, nodes=[
        {'id': 'outer', 'type': 'smart-prompt'}, {'id': 'image', 'type': 'smart-image'},
    ])
    _duplicate_568_legacy_snapshot(store, project, 'image', {'inputNodeIds': saved_inputs})
    before = store.canvas(project)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(_duplicate_568_call(project, {'node_ids': ['image']}))
    assert exc.value.status_code == 400
    assert exc.value.detail['code'] == 'INVALID_ARGUMENT'
    assert store.canvas(project) == before


@pytest.mark.parametrize('with_results', [False, True])
def test_duplicate_568_preserves_refs_not_receipts_or_marks(duplicate_568_store, with_results):
    store, project = duplicate_568_store
    old = _duplicate_568_media(store, project, 'red', 'old.png')
    new = _duplicate_568_media(store, project, 'green', 'new.png')
    output = _duplicate_568_media(store, project, 'blue', 'output.png')
    runtime = {
        **dict.fromkeys(('pending', 'queued', 'running', 'curated', 'marked', 'promptEditedByUser'), True),
        **dict.fromkeys(('pendingTasks', 'failedGenerationTasks', 'generationSubmissions', 'recoveredGenerationTasks'),
                        [{'provider_task': {'id': 'fixture-paid-receipt'}}]),
        **dict.fromkeys(('agentStatus', 'lastFailure', 'batchId', 'batchState', '_runMetaTargetId', 'userTouchedAt',
                        'taskId', 'output_id', 'occurrence_id', 'provider_task'), 'fixture-runtime'),
        **dict.fromkeys(('cloudUrl', 'uploadedUrl', 'originalRemoteUrl', 'tempCloudUrl', 'original_url',
                        'videoLastFrameUrl', 'preview_url'), 'https://fixture-runtime.invalid'),
    }
    raw_ref = {'asset_id': old, 'nodeId': 'outer-image', 'imageIndex': 0, 'kind': 'image', 'name': 'old.png'}
    raw_image = {**runtime, 'asset_id': output, 'kind': 'image', 'name': 'output.png', 'width': 10}
    nodes = [
        {'id': 'outer-image', 'type': 'smart-image', 'images': [{'asset_id': old, 'kind': 'image'}]},
        {'id': 'result', 'type': 'smart-image', 'x': 25, 'y': 55},
    ]
    edge = {'id': 'managed', 'from': 'outer-image', 'to': 'result', 'kind': 'input', 'agentRef': True,
            'asset_id': old, 'role': 'product', 'enabled': True, 'order': 1}
    _duplicate_568_seed(store, project, nodes, [edge])
    _duplicate_568_legacy_snapshot(store, project, 'result', {
        **runtime, 'images': [raw_image], 'prompt': 'echo @old.png', 'runModelPrompt': 'fixture-runtime',
        'reference_asset_ids': [old], 'runPromptRefs': [{**runtime, **raw_ref}], 'runInputRefs': [raw_ref],
        'runSettings': {'model': 'authored', 'videoMode': 'first_last_frame', 'videoAspect': '16:9',
                        '_videoMultimodalUserSet': True, 'outputFormat': 'png',
                        'videoTempShLinks': {'first': 'fixture-runtime'},
                        'rhParams': {'3::steps': {'value': '8', 'provider_task': 'fixture-runtime'},
                                     '4::image': {'value': 'https://fixture-runtime.invalid'}},
                        'provider_task': 'fixture-runtime'},
    })
    before = store.canvas(project)
    files = set((store.root / project / 'media').iterdir())
    history_path = store.root / project / 'history.json'
    history = history_path.read_bytes() if history_path.exists() else None
    args = {'node_ids': ['result'], 'dx': -13, 'dy': 11, 'replace_refs': {old: new}}
    if with_results:
        args['with_results'] = True
    receipt = asyncio.run(_duplicate_568_call(project, args))
    new_id = receipt['node_id_map']['result']
    canvas = store.canvas(project)
    copy = next(n for n in canvas['nodes'] if n['id'] == new_id)
    assert [n for n in canvas['nodes'] if n['id'] != new_id] == before['nodes']
    assert canvas['connections'][-1] == {**edge, 'id': canvas['connections'][-1]['id'], 'to': new_id, 'asset_id': new}
    assert copy['x'] == 12 and copy['y'] == 66
    assert copy['reference_asset_ids'] == [new]
    new_ref = {'asset_id': new, 'name': 'new.png', 'kind': 'image', 'mime_type': 'image/png'}
    assert copy['runInputRefs'] == [new_ref] and copy['runPromptRefs'] == [{**new_ref, 'name': 'old.png'}]
    assert copy['prompt'] == copy['promptDraftText'] == 'echo @old.png'
    assert copy['runSettings'] == {'model': 'authored', 'videoMode': 'first_last_frame', 'videoAspect': '16:9',
                                   '_videoMultimodalUserSet': True, 'outputFormat': 'png',
                                   'rhParams': {'3::steps': {'value': '8'}}}
    assert runtime.keys().isdisjoint(copy)
    assert 'fixture-runtime' not in repr(copy) and 'fixture-paid-receipt' not in repr(copy)
    if with_results:
        assert copy['images'] == [{'asset_id': output, 'kind': 'image', 'name': 'output.png', 'width': 10}]
    else:
        assert 'images' not in copy
    assert set((store.root / project / 'media').iterdir()) == files
    assert (history_path.read_bytes() if history_path.exists() else None) == history
    assert agent_ops_undo.undo_ops(store, project, op_id=receipt['op_id'])['reverted'] == [receipt['op_id']]
    assert store.canvas(project)['nodes'] == before['nodes']


def test_duplicate_568_preserves_safe_detached_mention_on_reload(duplicate_568_store):
    store, project = duplicate_568_store
    asset = _duplicate_568_media(store, project, 'red', 'asset.png')
    replacement = _duplicate_568_media(store, project, 'green', 'replacement.png')
    _duplicate_568_seed(store, project, [{'id': 'image', 'type': 'smart-image'}])
    locator = f'/api/project-library/{project}/media/{asset}'
    _duplicate_568_legacy_snapshot(store, project, 'image', {
        'promptDraftText': 'use @old <verbatim>',
        'promptDraftHtml': f'use <span class="mention-image-token" data-url="{locator}" data-name="old" '
                           'onclick="fixture-runtime">old</span> &lt;verbatim&gt;',
        'runInputRefs': [{'asset_id': asset}],
    })
    receipt = asyncio.run(_duplicate_568_call(project, {
        'node_ids': ['image'], 'replace_refs': {asset: replacement},
        'prompt_replace': [{'from': 'old', 'to': '\"new<&\"'}],
    }))
    copy_id = receipt['node_id_map']['image']
    canvas = store.canvas(project)
    duplicate = next(n for n in canvas['nodes'] if n['id'] == copy_id)
    assert 'fixture-runtime' not in duplicate['promptDraftHtml']
    assert duplicate['promptDraftText'] == 'use @\"new<&\" <verbatim>'
    assert [ref['asset_id'] for ref in duplicate['manualInputRefs']] == [replacement]
    # Browser reload drops detached run snapshots before the authored draft is loaded.
    duplicate.pop('runPromptRefs')
    duplicate.pop('runInputRefs')
    request = ReferenceGraph(canvas, project).resolve(copy_id)
    assert request['mentioned'] and request['displayPrompt'] == duplicate['promptDraftText']
    assert [ref['url'] for ref in request['refs']] == [f'/api/project-library/{project}/media/{replacement}']


@pytest.mark.parametrize('problem', ['foreign-replacement', 'foreign-locator', 'outer-edge', 'outer-node',
                                    'outer-scope', 'edge-scope', 'outer-index', 'outer-index-asset',
                                    'context-project', 'context-actor',
                                    'chat-frame', 'reference-frame', 'agent', 'conversation', 'unsupported'])
def test_duplicate_568_invalid_graph_and_scope_do_not_write(duplicate_568_store, problem):
    store, project = duplicate_568_store
    own = _duplicate_568_media(store, project, 'red', 'own.png')
    another = store.create_project('duplicate foreign fixture')['id']
    foreign = _duplicate_568_media(store, another, 'blue', 'foreign.png')
    nodes = [{'id': 'ok', 'type': 'smart-prompt'}, {'id': 'outer', 'type': 'smart-image', 'images': [{'asset_id': own}]}]
    target = {'id': 'target', 'type': 'smart-image'}
    nodes.append(target)
    args = {'node_ids': ['ok', 'target']}
    kwargs, edges = {}, []
    if problem == 'foreign-replacement':
        target['reference_asset_ids'] = [own]
        args['replace_refs'] = {own: foreign}
    elif problem == 'foreign-locator':
        pass  # Seed the legacy on-disk representation after the ordinary Store write.
    elif problem == 'outer-edge':
        edges = [{'id': 'invalid', 'from': 'missing', 'to': 'target', 'kind': 'input'}]
    elif problem == 'outer-node':
        target['sourceNodeId'] = 'missing'
    elif problem == 'outer-scope':
        nodes[1]['project_id'] = another
        target['sourceNodeId'] = 'outer'
    elif problem == 'edge-scope':
        edges = [{'id': 'invalid', 'from': 'outer', 'to': 'target', 'kind': 'input', 'source_project_id': another}]
    elif problem == 'outer-index':
        target['runInputRefs'] = [{'asset_id': own, 'nodeId': 'outer', 'imageIndex': 1}]
    elif problem == 'outer-index-asset':
        another_own = _duplicate_568_media(store, project, 'green', 'other-own.png')
        target['runInputRefs'] = [{'asset_id': another_own, 'nodeId': 'outer', 'imageIndex': 0}]
    elif problem == 'context-project':
        kwargs['context_project'] = another
    elif problem == 'context-actor':
        kwargs['actor'] = 'ok'
    elif problem in {'chat-frame', 'reference-frame'}:
        target.update(type='smart-group', layoutFrame=True, items=[], w=300, h=200)
        target['chatFrame' if problem == 'chat-frame' else 'refFrame'] = True
    else:
        target['type'] = {'agent': 'smart-agent', 'conversation': 'smart-conversation', 'unsupported': 'smart-local-edit'}[problem]
    _duplicate_568_seed(store, project, nodes, edges)
    if problem == 'foreign-locator':
        _duplicate_568_legacy_snapshot(store, project, 'target', {
            'refs': [{'asset_id': own, 'url': f'/api/project-library/{another}/media/{own}'}],
        })
    before = deepcopy(store.canvas(project))
    with pytest.raises(HTTPException) as exc:
        asyncio.run(_duplicate_568_call(project, args, **kwargs))
    assert exc.value.detail['code'] == ('REF_NOT_IN_PROJECT' if problem == 'foreign-replacement' else 'INVALID_ARGUMENT')
    assert store.canvas(project) == before


def test_duplicate_568_only_original_task_recovers_and_receives_output(tmp_path, monkeypatch):
    h = PaidImageHarness(tmp_path, monkeypatch)
    polled, release = Event(), Event()

    def pause_first_poll():
        polled.set()
        assert release.wait(8)

    h.before_poll = pause_first_poll
    h.poll_responses = [asyncio.CancelledError()]
    monkeypatch.setattr(api_agent_tools, '_broadcast_canvas_updated', AsyncMock())
    try:
        _duplicate_568_seed(h.store, h.project, [{'id': 'actor', 'type': 'smart-agent'}])
        task_id = h.submit(base_revision=h.store.canvas(h.project)['revision'])
        assert polled.wait(6)
        before = h.store.canvas(h.project)
        source = next(n for n in before['nodes'] if n['id'] == 'result-node')
        assert source['pendingTasks'][0]['provider_task']
        receipt = asyncio.run(_duplicate_568_call(h.project, {'node_ids': ['result-node']}))
        duplicate = receipt['node_id_map']['result-node']
        current = {n['id']: n for n in h.store.canvas(h.project)['nodes']}
        assert current['result-node'] == source
        assert 'pendingTasks' not in current[duplicate] and task_id not in repr(current[duplicate])
        assert h.posts == 1
        h.before_poll = None
        release.set()
        h.restart(task_id)
        opened = h.client.get(h.endpoint)
        assert opened.status_code == 200, opened.text
        restored = {n['id']: n for n in opened.json()['canvas']['nodes']}
        assert restored['result-node']['pendingTasks'][0]['taskId'] == task_id
        assert 'pendingTasks' not in restored[duplicate] and task_id not in repr(restored[duplicate])
        assert h.wait_terminal(task_id)['status'] == 'succeeded'
        finished = {n['id']: n for n in h.store.canvas(h.project)['nodes']}
        assert len(finished['result-node']['images']) == 1 and not finished[duplicate].get('images')
        assert [method for method, _ in h.calls] == ['POST', 'GET', 'GET']
    finally:
        release.set()
        h.close()
