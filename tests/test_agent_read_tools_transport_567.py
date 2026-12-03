"""Real Pi REST, hosted Codex and external MCP dispatch for #567."""
import json
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

import main
from app import project_sessions
from firefly_projects import ProjectStore


@pytest.fixture
def read_tools_567(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path / 'projects', snapshot_delay=0)
    project = store.create_project('Read tools synthetic project')['id']
    store.apply_mutations(project, [
        {'op': 'upsert_node', 'node': {'id': 'actor', 'type': 'smart-agent'}},
        {'op': 'upsert_node', 'node': {'id': 'picture', 'type': 'smart-image', 'title': 'Literal [A]+ B'}},
        {'op': 'upsert_node', 'node': {'id': 'other', 'type': 'smart-prompt', 'text': 'not a match'}},
    ], base_revision=0)
    store.flush(project)
    load_providers = Mock(return_value=[])
    monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', store)
    monkeypatch.setattr(main, 'load_api_providers', load_providers)
    library = tmp_path / 'private-prompts.json'
    monkeypatch.setattr(main, 'PROMPT_LIBRARY_PATH', str(library))
    try:
        with TestClient(main.app, base_url='http://127.0.0.1:3198') as client:
            yield client, store, project, load_providers, library
    finally:
        store.close()


def read_tool_mcp_567(client, project, tool, args, *, hosted):
    params = {'project': project, 'caller': 'hosted' if hosted else 'external'}
    if hosted:
        params['node'] = 'actor'
    response = client.post('/api/mcp', params=params, json={
        'jsonrpc': '2.0', 'id': 567, 'method': 'tools/call',
        'params': {'name': tool, 'arguments': args},
    })
    assert response.status_code == 200, response.text
    result = response.json()['result']
    if result['isError']:
        return result['structuredContent']
    return json.loads(result['content'][0]['text'])


@pytest.mark.parametrize(('tool', 'path', 'args'), [
    ('canvas.list_nodes', '/canvas/nodes', {'query': '[a]+', 'type': 'smart-image', 'starred': False, 'limit': 1}),
    ('models.list', '/agent/models', {}),
    ('prompts.search', '/agent/prompts/search', {'query': 'not an existing title', 'limit': 3}),
])
def test_567_reads_use_existing_transport_binding_without_side_effects(read_tools_567, monkeypatch, tool, path, args):
    client, store, project, load_providers, library = read_tools_567
    before = store.canvas(project)
    root_before = {item.relative_to(store.root) for item in store.root.rglob('*')}
    with monkeypatch.context() as guard:
        guard.setattr(store, 'open_project', Mock(side_effect=AssertionError('new read tools must not repair Store files')))
        pi = client.get(f'/api/projects/{project}{path}', params=args, headers={'X-Agent-Project': project})
        assert pi.status_code == 200, pi.text
        assert read_tool_mcp_567(client, project, tool, args, hosted=True) == pi.json()
        closed = read_tool_mcp_567(client, project, tool, args, hosted=False)
        assert closed['code'] == 'INVALID_ARGUMENT' and '没有打开' in closed['message'], closed
        tab = object()
        project_sessions.register_project_session(tab, project)
        try:
            assert read_tool_mcp_567(client, project, tool, args, hosted=False) == pi.json()
        finally:
            project_sessions.unregister_project_session(tab)
    if tool == 'canvas.list_nodes':
        assert [row['id'] for row in pi.json()['nodes']] == ['picture']
        assert pi.json()['total_matched'] == 1 and pi.json()['next_cursor'] is None
    if tool == 'models.list':
        assert load_providers.call_count == 3
        assert all(call.kwargs == {'read_only': True} for call in load_providers.call_args_list)
    assert not library.exists()
    assert store.canvas(project) == before
    assert {item.relative_to(store.root) for item in store.root.rglob('*')} == root_before


def test_567_canvas_cursor_and_invalid_query_are_consistent_on_rest_and_mcp(read_tools_567):
    client, store, project, _, _ = read_tools_567
    path = f'/api/projects/{project}/canvas/nodes'
    first = client.get(path, params={'limit': 1})
    assert first.status_code == 200, first.text
    cursor = first.json()['next_cursor']
    assert isinstance(cursor, str) and cursor
    revision = store.canvas(project)['revision']
    store.apply_mutations(project, [{'op': 'upsert_node', 'node': {
        'id': 'picture', 'title': 'Different title', 'type': 'smart-image',
    }}], base_revision=revision)
    stale_args = {'limit': 1, 'cursor': cursor}
    stale = client.get(path, params=stale_args)
    assert stale.status_code == 409 and stale.json()['detail']['code'] == 'CURSOR_STALE', stale.text
    assert read_tool_mcp_567(client, project, 'canvas.list_nodes', stale_args, hosted=True) == stale.json()['detail']
    for args in ({'starred': 'no'}, {'limit': 0}, {'limit': 201}):
        invalid = client.get(path, params=args)
        assert invalid.status_code == 400 and invalid.json()['detail']['code'] == 'INVALID_ARGUMENT', invalid.text
        assert read_tool_mcp_567(client, project, 'canvas.list_nodes', args, hosted=True)['code'] == 'INVALID_ARGUMENT'


def test_567_model_and_prompt_results_match_on_real_transports(read_tools_567, monkeypatch):
    client, store, project, load_providers, library = read_tools_567
    before = store.canvas(project)
    load_providers.return_value = [{
        'id': 'fixture-image', 'name': 'Synthetic provider', 'image_models': ['fixture-model'],
        'base_url': 'https://fixture-567.invalid', 'enabled': True,
    }]
    monkeypatch.setattr(main, 'provider_env_key_value', lambda provider_id: 'synthetic-key' if provider_id == 'fixture-image' else '')
    library.write_text(json.dumps({'libraries': [{
        'id': 'fixture-lib', 'name': 'Synthetic', 'items': [{
            'id': 'fixture-prompt', 'name': 'Prompt', 'category': 'other', 'positive': ('Literal example ' * 100).rstrip(),
        }],
    }]}), encoding='utf-8')
    source_bytes, source_mtime = library.read_bytes(), library.stat().st_mtime_ns
    tab = object()
    project_sessions.register_project_session(tab, project)
    try:
        for tool, path, args in (
            ('models.list', '/agent/models', {}),
            ('prompts.search', '/agent/prompts/search', {'query': 'literal'}),
            ('prompts.search', '/agent/prompts/search', {'id': 'fixture-prompt', 'library_id': 'fixture-lib'}),
        ):
            response = client.get(f'/api/projects/{project}{path}', params=args)
            assert response.status_code == 200, response.text
            result = response.json()
            assert result == read_tool_mcp_567(client, project, tool, args, hosted=True)
            assert result == read_tool_mcp_567(client, project, tool, args, hosted=False)
            if tool == 'models.list':
                assert [(model['provider_id'], model['model']) for model in result['models']] == [('fixture-image', 'fixture-model')]
                assert not any(secret in response.text for secret in ('synthetic-key', 'fixture-567.invalid', 'base_url'))
            else:
                entry, = result['items']
                assert entry['id'] == 'fixture-prompt' and entry['truncated'] is ('id' not in args)
                if 'id' in args:
                    assert entry['positive'] == ('Literal example ' * 100).rstrip()
    finally:
        project_sessions.unregister_project_session(tab)
    assert (library.read_bytes(), library.stat().st_mtime_ns) == (source_bytes, source_mtime)
    assert store.canvas(project) == before
    assert load_providers.call_count == 3


def test_567_corrupt_prompt_library_is_not_replaced_on_either_route(read_tools_567):
    client, _, project, _, library = read_tools_567
    library.write_bytes(b'{malformed prompt fixture')
    snapshot = (library.read_bytes(), library.stat().st_mtime_ns)
    response = client.get(f'/api/projects/{project}/agent/prompts/search')
    assert response.status_code == 500 and response.json()['detail']['code'] == 'PROMPT_LIBRARY_CORRUPT', response.text
    assert read_tool_mcp_567(client, project, 'prompts.search', {}, hosted=True) == response.json()['detail']
    assert (library.read_bytes(), library.stat().st_mtime_ns) == snapshot
