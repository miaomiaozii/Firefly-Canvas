"""Public-route consumers distinguish Excel imports even when their labels match."""
import io
import json
import re
import socket
import threading
from uuid import UUID
from zipfile import ZipFile

import httpx
import pytest
import requests
from PIL import Image

import main
from app.routers import api_agent_tools
from layout_engine import DEFAULT_IMAGE_MODEL
from tests.test_excel_reimport_552 import excel_canvas_552, excel_expand_552, excel_http_552, excel_plan_552


IMPORTS = (
    ('5e1d7a15-ba4d-4895-ab67-e0283d99ea10', '甲工作簿需求'),
    ('673aa657-422f-44d3-9047-f64a0a797b96', '乙工作簿需求'),
)
LEGACY_MARKER = '旧版保留需求'


@pytest.fixture(autouse=True)
def no_provider_calls(monkeypatch):
    attempts = []

    def deny(seam):
        def blocked(*args, **kwargs):
            attempts.append(seam)
            raise AssertionError(f'Unexpected paid or network call: {seam}')
        return blocked

    def deny_async(seam):
        blocked = deny(seam)

        async def reject(*args, **kwargs):
            blocked(*args, **kwargs)
        return reject

    monkeypatch.setattr(api_agent_tools, 'trigger_generation_core', deny_async('Agent generation'))
    monkeypatch.setattr(main, 'generate_ai_image', deny_async('image provider'))
    monkeypatch.setattr(httpx.HTTPTransport, 'handle_request', deny('HTTPX transport'))
    monkeypatch.setattr(httpx.AsyncHTTPTransport, 'handle_async_request', deny_async('async HTTPX transport'))
    monkeypatch.setattr(requests.Session, 'send', deny('Requests transport'))
    monkeypatch.setattr(socket, 'getaddrinfo', deny('DNS'))

    # Windows asyncio uses an internal loopback socketpair; TestClient needs no HTTP socket.
    pair_state = threading.local()
    original_pair = socket.socketpair

    def socketpair(*args, **kwargs):
        pair_state.active = True
        try:
            return original_pair(*args, **kwargs)
        finally:
            pair_state.active = False

    def guard_connect(name):
        original = getattr(socket.socket, name)
        blocked = deny(f'socket {name}')

        def connect(sock, address):
            if getattr(pair_state, 'active', False) and address[0] in ('127.0.0.1', '::1'):
                return original(sock, address)
            return blocked()
        return connect

    monkeypatch.setattr(socket, 'socketpair', socketpair)
    for name in ('connect', 'connect_ex'):
        monkeypatch.setattr(socket.socket, name, guard_connect(name))

    # Route the default Excel model through a fake catalog, never the user's provider settings.
    providers = [{
        'id': 'offline', 'enabled': True, 'primary': True, 'protocol': 'openai',
        'base_url': 'https://example.invalid/v1', 'api_key': 'stub', 'image_models': [DEFAULT_IMAGE_MODEL],
        'image_model_capabilities': {DEFAULT_IMAGE_MODEL: {
            'max_references': 20, 'arbitrary_size': True, 'resolutions': ['1k'], 'aspect_ratios': ['1:1'],
        }},
    }]
    monkeypatch.setattr(main, 'load_api_providers', lambda **kwargs: providers)
    yield
    assert attempts == []


def patch_canvas(client, project, canvas, *mutations):
    response = client.patch(f'/api/project-library/{project}/canvas', json={
        'base_revision': canvas['revision'], 'mutations': list(mutations),
    })
    assert response.status_code == 200, response.text


def excel_consumer_upsert(node):
    return {'op': 'upsert_node', 'node': node}


@pytest.fixture
def imported_slots(excel_http_552):
    client, project, store = excel_http_552
    plans = [excel_plan_552(client, marker) for _, marker in IMPORTS]
    original = plans[0]['tasks'][0]
    assert [(p['tasks'][0]['name'], p['tasks'][0]['display_no']) for p in plans] == [
        (original['name'], original['display_no']), (original['name'], original['display_no']),
    ]

    # A saved legacy slot must coexist with both imports without being moved or renamed.
    metadata = {'excel_task_id': 'excel_1', 'excel_section': original['section'], 'excel_task_data': {
        **original, 'task_id': 'excel_1', 'requirements': LEGACY_MARKER, 'base_prompt': LEGACY_MARKER,
    }}
    legacy_prompt = {'id': 'excel_1-prompt', 'type': 'smart-prompt', 'text': LEGACY_MARKER,
                     'title': f"{original['display_no']} {original['name']}", **metadata}
    legacy_slot = {'id': 'excel_1-image', 'type': 'smart-image', 'title': f"生成 {original['display_no']}",
                   'runSettings': {'model': DEFAULT_IMAGE_MODEL, 'aspect_ratio': '1:1'}, **metadata}
    legacy_edge = {'id': 'excel_1-prompt-excel_1-image', 'kind': 'flow',
                   'from': legacy_prompt['id'], 'to': legacy_slot['id']}
    patch_canvas(client, project, excel_canvas_552(client, project), excel_consumer_upsert({'id': 'actor', 'type': 'smart-agent'}),
                 excel_consumer_upsert(legacy_prompt), excel_consumer_upsert(legacy_slot), {'op': 'upsert_edge', 'edge': legacy_edge})
    seeded = excel_canvas_552(client, project)

    receipts = []
    for (key, _), plan in zip(IMPORTS, plans):
        response = excel_expand_552(client, project, plan, key)
        assert response.status_code == 200, response.text
        receipt = response.json()
        assert not receipt['replayed']
        assert len(receipt['node_ids']) == 2 and len(receipt['edge_ids']) == 1
        receipts.append(receipt)

    canvas = excel_canvas_552(client, project)
    nodes = {node['id']: node for node in canvas['nodes']}
    edges = {edge['id']: edge for edge in canvas['connections']}
    assert all(nodes[node['id']] == node for node in seeded['nodes'])
    assert edges[legacy_edge['id']] == seeded['connections'][0]
    assert len(nodes) == len(seeded['nodes']) + 4 and len(edges) == 3

    slots = []
    for (key, marker), receipt in zip(IMPORTS, receipts):
        pair = {nodes[ident]['type']: nodes[ident] for ident in receipt['node_ids']}
        assert set(pair) == {'smart-image', 'smart-prompt'}
        image, prompt = pair['smart-image'], pair['smart-prompt']
        identity = f'excel-{UUID(key).hex}-1'
        for node in (image, prompt):
            assert node['excel_task_id'] == node['excel_task_data']['task_id'] == identity
        assert prompt['title'] == legacy_prompt['title'] and image['title'] == legacy_slot['title']
        assert marker in prompt['text']
        edge = edges[receipt['edge_ids'][0]]
        assert (edge['from'], edge['to']) == (prompt['id'], image['id'])
        slots.append(image)
    return client, project, store, [*slots, nodes[legacy_slot['id']]]


def excel_consumer_png(color):
    buffer = io.BytesIO()
    Image.new('RGB', (8, 8), color).save(buffer, 'PNG')
    return buffer.getvalue()


def open_zip(response):
    assert response.status_code == 200, response.text
    assert response.headers['content-type'] == 'application/zip'
    return ZipFile(io.BytesIO(response.content))


def test_excel_selected_collect_and_export_keep_import_outputs_separate_552(imported_slots):
    client, project, store, (a, b, legacy) = imported_slots
    colors = ('red', 'green', 'blue', 'yellow')
    data = [excel_consumer_png(color) for color in colors]
    a1, a2, b1, l1 = assets = [store.import_media(project, raw, f'{color}.png', 'image/png')['asset_id']
                               for color, raw in zip(colors, data)]
    assert len(set(assets)) == len(assets)
    payload = dict(zip(assets, data))
    by_node = {a['id']: [a1, a2], b['id']: [b1], legacy['id']: [l1]}
    patch_canvas(client, project, excel_canvas_552(client, project), *[
        excel_consumer_upsert({**slot, 'images': [{'asset_id': asset, 'kind': 'image'} for asset in by_node[slot['id']]], 'pending': 0})
        for slot in (a, b, legacy)
    ])

    tags = {a['id']: ['甲'], b['id']: ['乙']}
    for node_id, tag in tags.items():
        response = client.post('/api/excel/tag-node', json={'project_id': project, 'node_id': node_id, 'tags': tag})
        assert response.status_code == 200, response.text
        assert response.json()['node_id'] == node_id
    before = {node['id']: node for node in excel_canvas_552(client, project)['nodes'] if node['id'] in by_node}
    for selection, expected in (([a['id']], [a['id']]), ([b['id']], [b['id']]),
                                ([b['id'], legacy['id'], a['id']], [b['id'], a['id']])):
        response = client.post('/api/excel/collect-nodes', json={'project_id': project, 'node_ids': selection})
        with open_zip(response) as archive:
            assert response.headers['content-disposition'] == 'attachment; filename=excel_import_results.zip'
            assert archive.namelist() == ['nodes.json']
            rows = json.loads(archive.read('nodes.json'))
            assert rows == [before[node_id] for node_id in expected]
            for row in rows:
                assert row['curated'] is True and row['tags'] == tags[row['id']]
                assert [image['asset_id'] for image in row['images']] == by_node[row['id']]
    assert {node['id']: node for node in excel_canvas_552(client, project)['nodes'] if node['id'] in by_node} == before

    a_base, b_base, legacy_base = [f"{node['excel_task_id']}_主图方案_主图_1" for node in (a, b, legacy)]

    def assert_export(selection, selected_nodes, entries):
        response = client.post('/api/excel/export-zip', json={'project_id': project, **selection})
        with open_zip(response) as archive:
            assert re.fullmatch(r'attachment; filename=excel_export_\d+\.zip', response.headers['content-disposition'])
            assert archive.namelist() == [file for file, _, _ in entries] + ['manifest.json', 'nodes.json']
            assert json.loads(archive.read('nodes.json')) == [before[node_id] for node_id in selected_nodes]
            assert json.loads(archive.read('manifest.json')) == [
                {'file': file, 'node_id': node_id, 'asset_id': asset, 'kind': 'image'}
                for file, node_id, asset in entries
            ]
            for file, _, asset in entries:
                assert archive.read(file) == payload[asset]

    selected = [b['id'], legacy['id'], a['id']]
    assert_export({'node_ids': selected}, selected, [
        (f'{b_base}.png', b['id'], b1), (f'{legacy_base}.png', legacy['id'], l1),
        (f'{a_base}.png', a['id'], a1), (f'{a_base}_2.png', a['id'], a2),
    ])
    assert_export({'asset_ids': [b1, a2, b1]}, [a['id'], b['id']], [
        (f'{a_base}.png', a['id'], a2), (f'{b_base}.png', b['id'], b1),
    ])


def test_agent_batch_preflight_keeps_both_imports_and_legacy_distinct_552(imported_slots):
    client, project, _, (a, b, legacy) = imported_slots
    # Canvas admission requires an explicit provider on each node, even for read-only preflight.
    patch_canvas(client, project, excel_canvas_552(client, project), *[
        excel_consumer_upsert({**slot, 'runSettings': {**slot['runSettings'], 'provider_id': 'offline'}})
        for slot in (a, b, legacy)
    ])
    canvas = excel_canvas_552(client, project)
    path = f'/api/projects/{project}/generate/preflight'

    def preflight(ids):
        return client.post(path, params={'agent_node_id': 'actor'}, headers={'X-Agent-Project': project},
                           json={'node_ids': ids})

    order = [b['id'], legacy['id'], a['id']]
    markers = [IMPORTS[1][1], LEGACY_MARKER, IMPORTS[0][1]]
    response = preflight(order)
    assert response.status_code == 200, response.text
    preview = response.json()
    assert [item['node_id'] for item in preview['items']] == order, preview
    assert len({item['item_id'] for item in preview['items']}) == len(order)
    assert preview['total_images'] == len(order)
    assert preview['models_used'] == [DEFAULT_IMAGE_MODEL]
    assert preview['blockers'] == [{'node_id': ident, 'code': 'MISSING_PRODUCT_REF'} for ident in order]
    for item, expected in zip(preview['items'], markers):
        assert item['provider'] == 'offline' and item['refs'] == []
        for field in ('user_prompt', 'final_prompt'):
            assert {marker for marker in markers if marker in item[field]} == {expected}

    duplicate = preflight([a['id'], b['id'], a['id']])
    assert duplicate.status_code == 400, duplicate.text
    assert duplicate.json()['detail']['code'] == 'INVALID_ARGUMENT'
    assert 'Duplicate generation nodes' in duplicate.text
    assert excel_canvas_552(client, project) == canvas
