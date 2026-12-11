"""#727: partial browser results must be terminal for Python consumers."""
import asyncio
from contextlib import closing
from io import BytesIO
from types import SimpleNamespace

from PIL import Image
import pytest

import main
from firefly_projects import ProjectStore


@pytest.mark.parametrize('status', ['succeeded', 'partial_failed'])
def test_wait_for_browser_result_returns_terminal_snapshot(tmp_path, monkeypatch, status):
    from app.routers import api_agent_tools as agent

    now = 100
    sleeps = []

    async def advance_to_deadline(delay):
        nonlocal now
        sleeps.append(delay)
        now += 1

    task_id = 'project_img_wait_727'
    result = {'history_record': {'status': status, 'outputs': [{'asset_id': 'synthetic-output'}]}}
    monkeypatch.setattr(agent, 'time', SimpleNamespace(time=lambda: now))
    monkeypatch.setattr(agent, 'asyncio', SimpleNamespace(sleep=advance_to_deadline))
    with closing(ProjectStore(tmp_path, snapshot_delay=0)) as store:
        project_id = store.create_project('wait for browser task')['id']
        monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', store)
        monkeypatch.setattr(agent, 'CANVAS_TASKS', {task_id: {
            'type': 'project-online-image', 'project_id': project_id, 'status': status, 'result': result,
        }})
        actual = asyncio.run(agent.wait_for_task_core(project_id, task_id, timeout=1))

    assert actual['status'] == status, actual
    assert actual['result'] == result
    assert not sleeps


def test_stale_upsert_retires_marker_from_persisted_partial_result(tmp_path):
    node_id, other_id = 'result', 'unrelated-node'
    task_id = 'project_img_receipt_727'
    marker = {'idempotencyKey': 'receipted-request'}
    unrelated = {'idempotencyKey': 'different-request'}
    node = {'id': node_id, 'type': 'smart-image', 'images': []}

    def upsert(value):
        return {'op': 'upsert_node', 'node': value}

    with closing(ProjectStore(tmp_path, snapshot_delay=0)) as store:
        project_id = store.create_project('persisted partial receipt')['id']
        created = store.apply_mutations(project_id, [upsert(node)], base_revision=0)
        store.begin_image_generation(project_id, node_id, {
            'taskId': task_id, 'count': 2, **marker,
        }, base_revision=created['revision'])
        png = BytesIO()
        Image.new('RGB', (1, 1)).save(png, format='PNG')
        asset = store.import_media(project_id, png.getvalue(), 'output.png', 'image/png',
                                   {'type': 'online_generation'})
        output = {'asset_id': asset['asset_id'], 'kind': 'image'}
        store.fail_image_generation(project_id, node_id, task_id, {
            'id': task_id, 'task_id': task_id, 'result_node_id': node_id,
            'type': 'online-image', 'status': 'partial_failed', 'partial_generation': True,
            'idempotency_key': marker['idempotencyKey'], 'outputs': [output],
        }, require_pending=True, images=[output])
        store.flush(project_id)

    with closing(ProjectStore(tmp_path, snapshot_delay=0)) as store:
        canvas = store.open_project(project_id)['canvas']
        history, = canvas['history']
        assert history['status'] == 'partial_failed'
        assert history['outputs'][0]['asset_id'] == asset['asset_id']
        owner, = canvas['nodes']
        assert not owner.get('pendingTasks')
        store.apply_mutations(project_id, [
            upsert({**owner, 'pending': 2, 'generationSubmissions': [marker, unrelated]}),
            upsert({**node, 'id': other_id, 'generationSubmissions': [marker]}),
        ], base_revision=canvas['revision'])
        by_id = {value['id']: value for value in store.canvas(project_id)['nodes']}
        assert by_id[node_id]['generationSubmissions'] == [unrelated]
        assert by_id[node_id]['pending'] == 1
        assert by_id[other_id]['generationSubmissions'] == [marker]


_DAY = 24 * 60 * 60


@pytest.mark.parametrize('status,kind,age,expired', [
    ('partial_failed', 'project-online-image', _DAY + 1, True),
    ('timeout', 'project-online-image', _DAY + 1, True),
    ('succeeded', 'project-online-image', _DAY + 1, True),
    ('failed', 'project-online-image', _DAY + 1, True),
    ('cancelled', 'project-online-image', _DAY + 1, True),
    ('partial_failed', 'project-online-image', _DAY, False),
    ('timeout', 'project-online-image', _DAY - 1, False),
    ('queued', 'project-online-image', _DAY + 1, False),
    ('running', 'project-online-image', _DAY + 1, False),
    ('registering', 'project-online-image', _DAY + 1, False),
    ('download_failed', 'project-online-image', _DAY + 1, False),
    ('timeout', 'project-online-video', _DAY + 1, False),
], ids=[
    'expired-partial', 'expired-timeout', 'expired-success', 'expired-failure', 'expired-cancelled',
    'partial-at-cutoff', 'fresh-timeout', 'queued', 'running', 'registering', 'download-failed', 'video-timeout',
])
def test_image_reservation_expires_only_old_terminal_image_tasks(monkeypatch, status, kind, age, expired):
    from app.routers import api_project_library as library

    now = 3 * _DAY
    old_id, new_id = 'project_img_old_727', 'project_img_new_727'
    tasks = {old_id: {'status': status, 'type': kind, 'project_id': 'other-project',
                      'updated_at': now - age, 'created_at': now - 2 * _DAY}}
    futures = {old_id: object()}
    monkeypatch.setattr(library, 'time', SimpleNamespace(time=lambda: now))
    monkeypatch.setattr(library, 'CANVAS_TASKS', tasks)
    monkeypatch.setattr(library, 'PROJECT_IMAGE_GENERATION_FUTURES', futures)
    request = library.ProjectImageGenerationRequest(prompt='local fixture', result_node_id='result', base_revision=0)
    route = SimpleNamespace(provider_id='synthetic', model='synthetic', to_dict=dict)

    assert library.reserve_project_image_task('test-project', new_id, request, route) is None
    assert tasks[new_id]['status'] == 'registering'
    assert (old_id not in tasks, old_id not in futures) == (expired, expired)
