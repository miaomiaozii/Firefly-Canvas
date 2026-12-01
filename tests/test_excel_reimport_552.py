"""The page's upload and expand endpoints must never replace an existing import."""
from base64 import b64decode
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from threading import Barrier
from uuid import UUID

import firefly_projects

from fastapi.testclient import TestClient
import pytest

import main
from app.routers import api_excel_expand, api_project_library
from firefly_projects import ProjectStore
from tests.test_excel_importer import make_xlsx_bytes


@pytest.fixture
def excel_http_552(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path / 'projects', snapshot_delay=0)
    monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', store)
    monkeypatch.setattr(api_excel_expand, '_app_main', main)
    monkeypatch.setattr(api_project_library, '_app_main', main)
    project = store.create_project('Excel import 552')['id']
    with TestClient(main.app, base_url='http://127.0.0.1', headers={'origin': 'http://127.0.0.1'}) as client:
        yield client, project, store
    store.close()


def excel_plan_552(client, marker):
    source = make_xlsx_bytes({'图片方案': [['名称', '要求'], ['1、主图1', marker]]})
    response = client.post('/api/excel/import-plan', files={'file': ('fixture.xlsx', source)})
    assert response.status_code == 200, response.text
    assert len(response.json()['tasks']) == 1
    return response.json()


def excel_expand_552(client, project, plan, key):
    return client.post('/api/excel/expand-plan', json={
        'project_id': project, 'plan': plan, 'import_key': key,
    })


def excel_canvas_552(client, project):
    response = client.get(f'/api/project-library/{project}')
    assert response.status_code == 200, response.text
    return response.json()['canvas']


@pytest.mark.parametrize('second', [None, '甲需求', '乙需求'], ids=['control', 'same-sheet', 'other-sheet'])
def test_excel_reimport_preserves_every_existing_node_and_edge_552(excel_http_552, second):
    client, project, store = excel_http_552
    first = excel_plan_552(client, '甲需求')
    response = excel_expand_552(client, project, first, '46b8b021-b660-4149-849a-4022ac063f3c')
    assert response.status_code == 200, response.text
    created = excel_canvas_552(client, project)
    prompt = deepcopy(next(node for node in created['nodes'] if node['type'] == 'smart-prompt'))
    image = deepcopy(next(node for node in created['nodes'] if node['type'] == 'smart-image'))
    png = b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a7S0AAAAASUVORK5CYII=')
    media = store.import_media(project, png, 'prior.png', 'image/png')
    prompt.update(text='用户修改的提示词', x=5000, y=-400)
    image.update(images=[{'asset_id': media['asset_id'], 'kind': 'image'}], x=5400, y=-400, pending=0)
    image['runSettings'].update(model='user-selected', aspect_ratio='4:3', prompt='用户确认的生图提示')
    edge = {**created['connections'][0], 'label': '用户连接'}
    response = client.patch(f'/api/project-library/{project}/canvas', json={
        'base_revision': created['revision'], 'mutations': [
            {'op': 'upsert_node', 'node': prompt}, {'op': 'upsert_node', 'node': image},
            {'op': 'upsert_edge', 'edge': edge},
        ],
    })
    assert response.status_code == 200, response.text
    before = excel_canvas_552(client, project)
    if second is not None:
        response = excel_expand_552(client, project, excel_plan_552(client, second), 'be4e73c1-5373-41fc-880b-a26bba236389')
        assert response.status_code == 200, response.text
    after = excel_canvas_552(client, project)
    old_ids = {node['id'] for node in before['nodes']}
    old_edges = {edge['id'] for edge in before['connections']}
    assert [node for node in after['nodes'] if node['id'] in old_ids] == before['nodes']
    assert [edge for edge in after['connections'] if edge['id'] in old_edges] == before['connections']
    assert len(after['nodes']) == (2 if second is None else 4)
    assert len(after['connections']) == (1 if second is None else 2)
    if second is not None:
        added = [node for node in after['nodes'] if node['id'] in response.json()['node_ids']]
        assert len(added) == 2
        assert min(node['x'] for node in added) >= max(node['x'] + node['w'] for node in before['nodes'])
        assert {node['excel_task_id'] for node in added}.isdisjoint(node['excel_task_id'] for node in before['nodes'])
        assert {node['excel_task_data']['display_no'] for node in added} == {prompt['excel_task_data']['display_no']}


@pytest.mark.parametrize('concurrent', [False, True], ids=['sequential', 'concurrent'])
def test_excel_same_confirmation_is_committed_once_552(excel_http_552, concurrent):
    client, project, store = excel_http_552
    plan = excel_plan_552(client, '幂等需求')
    key = '15550c5b-2b38-4317-a5ca-0507142d13c1'
    if concurrent:
        ready = Barrier(2)

        def submit():
            ready.wait(timeout=5)
            return excel_expand_552(client, project, plan, key)

        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = [pool.submit(submit) for _ in range(2)]
            responses = [response.result(timeout=10) for response in responses]
    else:
        responses = [excel_expand_552(client, project, plan, key) for _ in range(2)]
    assert [response.status_code for response in responses] == [200, 200]
    receipts = [{**response.json()} for response in responses]
    assert sorted(receipt.pop('replayed') for receipt in receipts) == [False, True]
    assert receipts[0] == receipts[1]
    canvas = excel_canvas_552(client, project)
    assert canvas['revision'] == 1
    assert len(canvas['nodes']) == 2 and len(canvas['connections']) == 1
    assert set(receipts[0]['node_ids']) == {node['id'] for node in canvas['nodes']}
    conflict = excel_expand_552(client, project, excel_plan_552(client, '另一份计划'), key)
    assert conflict.status_code == 409 and excel_canvas_552(client, project) == canvas

    response = client.patch(f'/api/project-library/{project}/canvas', json={
        'base_revision': canvas['revision'], 'force_empty': True,
        'mutations': [{'op': 'remove_node', 'node_id': node_id} for node_id in receipts[0]['node_ids']],
    })
    assert response.status_code == 200, response.text
    store.flush(project)
    reopened = ProjectStore(store.root, snapshot_delay=0)
    try:
        assert reopened.canvas(project)['nodes'] == []
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(main, 'FIREFLY_PROJECT_STORE', reopened)
            replay = excel_expand_552(client, project, plan, key)
            assert replay.status_code == 200 and replay.json() == {**receipts[0], 'replayed': True}
            assert excel_canvas_552(client, project)['nodes'] == []
    finally:
        reopened.close()


@pytest.mark.parametrize('collision', ['node', 'edge'])
def test_excel_target_collision_leaves_canvas_and_revision_untouched_552(excel_http_552, collision):
    client, project, store = excel_http_552
    plan = excel_plan_552(client, '冲突控制')
    key = '46542684-dd71-4385-ae61-590623183b69'
    task_id = f'excel-{UUID(key).hex}-1'
    if collision == 'node':
        mutation = {'op': 'upsert_node', 'node': {'id': f'{task_id}-image', 'type': 'smart-prompt', 'text': 'keep'}}
    else:
        edge = {'id': f'{task_id}-prompt-{task_id}-image', 'from': 'old-from', 'to': 'old-to'}
        mutation = {'op': 'upsert_edge', 'edge': edge}
    store.apply_mutations(project, [mutation], base_revision=0)
    store.flush(project)
    before = excel_canvas_552(client, project)
    raw = (store.root / project / 'canvas.json').read_bytes()
    response = excel_expand_552(client, project, plan, key)
    assert response.status_code == 409, response.text
    assert excel_canvas_552(client, project) == before
    assert (store.root / project / 'canvas.json').read_bytes() == raw


@pytest.mark.parametrize('fail_after_replace', [False, True])
def test_excel_retry_recovers_across_canvas_replace_552(excel_http_552, monkeypatch, fail_after_replace):
    client, project, store = excel_http_552
    plan = excel_plan_552(client, '落盘边界')
    key = '7be39a01-0b90-44e8-9e46-eaaad76708d6'
    real_write = firefly_projects._write_json_atomic

    def fault(path, *args, **kwargs):
        if path.name == 'canvas.json' and not fail_after_replace:
            raise OSError('before canvas replacement')
        if path.name == 'history.json' and fail_after_replace:
            raise OSError('after canvas replacement')
        return real_write(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(firefly_projects, '_write_json_atomic', fault)
        with pytest.raises(OSError, match='canvas replacement'):
            excel_expand_552(client, project, plan, key)
    assert len(excel_canvas_552(client, project)['nodes']) == (2 if fail_after_replace else 0)
    retry = excel_expand_552(client, project, plan, key)
    assert retry.status_code == 200 and retry.json()['replayed'] is fail_after_replace
    assert len(excel_canvas_552(client, project)['nodes']) == 2
