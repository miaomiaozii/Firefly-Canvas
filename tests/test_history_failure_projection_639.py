"""#639: exercise project history routes and the persisted node projection together."""
import asyncio
import copy
import uuid

import pytest

from firefly_projects import ProjectNotFound, ProjectStoreError
from tests.test_history_undo_receipts_594 import library_594, no_network_594, read_json_594, write_json_594


TASK = 'image-task-under-test'
OWNER = 'result'
RAW_FAILURE = {'taskId': TASK, 'error': 'synthetic failure', 'at': 20, 'display': {'lines': ['原样', '  ']}}
STANDALONE = {'taskId': 'standalone-543', 'error': 'newer failure without history', 'at': 30}
OLD = {'task_id': TASK, 'error': 'old alias without attribution', 'at': 10}


def projection_639_node(canvas, node_id=OWNER):
    return next(n for n in canvas['nodes'] if n['id'] == node_id)


def failures(canvas, node_id=OWNER):
    return projection_639_node(canvas, node_id).get('failedGenerationTasks', [])


def seed_failure_projection_639(lib, *, siblings=(), history=None, owner_update=None, cross_node=True, media=False):
    project = lib.project('synthetic #639')
    images = []
    if media:
        imported = lib.store.import_media(project, b'synthetic #639 media', '639.png', 'image/png',
                                          {'type': 'online_generation'})
        images.append({'asset_id': imported['asset_id'], 'kind': 'image',
                       'output_id': 'output-' + uuid.uuid4().hex, 'output_order': 0})
    row = {'id': 'generation-' + uuid.uuid4().hex, 'task_id': TASK, 'result_node_id': OWNER,
           'type': 'online-image', 'status': 'failed', 'upstream_task_id': '',
           'created_at': 10, 'completed_at': 20, 'error': RAW_FAILURE['error'],
           'idempotency_key': 'request-639', 'outputs': images, **(history or {})}
    lib.store.fail_image_generation(project, OWNER, TASK, row)
    owner = {**projection_639_node(lib.store.canvas(project)), 'images': images,
             'failedGenerationTasks': [RAW_FAILURE, *siblings], **(owner_update or {})}
    updates = [{'op': 'upsert_node', 'node': owner}]
    if cross_node:
        updates.append({'op': 'upsert_node', 'node': {**owner, 'id': 'neighbor',
                        'failedGenerationTasks': [RAW_FAILURE]}})
    lib.store.apply_mutations(project, updates, base_revision=lib.store.canvas(project)['revision'])
    lib.store.flush(project)
    before = lib.store.canvas(project)
    assert before['history'] == [row]
    assert failures(before) == owner['failedGenerationTasks']
    return project, row


async def delete_failure_projection_639(lib, client, project, row, route='delete'):
    response = await client.post(f'/api/project-library/{project}/history/{route}', json={
        'history_id': row['id'], 'base_revision': lib.store.canvas(project)['revision'],
    })
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['ok'] and not result['canvas']['history']
    return result


async def cold_open(lib, client, project):
    lib.reopen()
    response = await client.get(f'/api/project-library/{project}')
    assert response.status_code == 200, response.text
    return response.json()['canvas']


def test_record_only_removes_only_the_exact_owner_task(library_594):
    lib = library_594
    project, row = seed_failure_projection_639(lib, siblings=[OLD, STANDALONE])

    async def run():
        async with lib.client() as client:
            result = await delete_failure_projection_639(lib, client, project, row)
            assert failures(result['canvas']) == [OLD, STANDALONE]
            assert failures(result['canvas'], 'neighbor') == [RAW_FAILURE]

    asyncio.run(run())


def test_record_only_failure_does_not_reappear_on_cold_open(library_594):
    lib = library_594
    project, row = seed_failure_projection_639(lib, cross_node=False)

    async def run():
        async with lib.client() as client:
            await delete_failure_projection_639(lib, client, project, row)
            reopened = await cold_open(lib, client, project)
            assert reopened['history'] == []
            assert failures(reopened) == []

    asyncio.run(run())


def test_agent_image_receipt_uses_shared_delete_route_and_agent_read(library_594, monkeypatch):
    from app.routers import api_agent_tools

    lib = library_594
    monkeypatch.setattr(api_agent_tools, '_app_main', lib.app)
    project, row = seed_failure_projection_639(lib, history={'agent_id': 'test-agent', 'op_id': 'agent-operation',
                                     'replay_safe': True, 'automatic_retry': False}, cross_node=False)

    async def run():
        async with lib.client() as client:
            before = await api_agent_tools.list_nodes_core(project, status='failed')
            assert [n['id'] for n in before['nodes']] == [OWNER]
            await delete_failure_projection_639(lib, client, project, row)
            await cold_open(lib, client, project)
            assert (await api_agent_tools.list_nodes_core(project, status='failed'))['count'] == 0
            empty = await api_agent_tools.list_nodes_core(project, status='empty')
            assert [n['id'] for n in empty['nodes']] == [OWNER]

    asyncio.run(run())


def with_media(lib):
    project, row = seed_failure_projection_639(lib, cross_node=False, media=True)
    return project, row, row['outputs'][0]['asset_id']


def test_delete_with_media_clears_failure_and_history_undo_leaves_media_in_trash(library_594):
    lib = library_594
    project, row, asset = with_media(lib)

    async def run():
        async with lib.client() as client:
            deleted = await delete_failure_projection_639(lib, client, project, row, 'delete-with-media')
            assert [m['asset_id'] for m in deleted['deleted']] == [asset]
            destroyed = await cold_open(lib, client, project)
            assert failures(destroyed) == []
            assert projection_639_node(destroyed)['images'] == []
            restored = await lib.restore(client, project, deleted['undo_id'])
            assert restored.status_code == 200, restored.text
            recovered = restored.json()['canvas']
            assert recovered['history'] == [{**row, 'outputs': []}]
            assert failures(recovered) == [RAW_FAILURE]
            assert projection_639_node(recovered)['images'] == []
            with pytest.raises(ProjectNotFound):
                lib.store.media_record(project, asset)

    asyncio.run(run())


def test_with_media_rolls_back_failure_projection_when_media_transaction_fails(library_594, monkeypatch):
    lib = library_594
    project, row, asset = with_media(lib)

    def checkpoint(stage):
        if stage == 'after_canvas':
            raise ProjectStoreError('synthetic #639 I/O failure')

    monkeypatch.setattr(lib.store, '_original_transaction_checkpoint', checkpoint)
    with pytest.raises(ProjectStoreError, match='synthetic #639'):
        lib.store.delete_history_record_with_media(project, row['id'],
                                                   base_revision=lib.store.canvas(project)['revision'])
    lib.reopen()
    before = lib.store.canvas(project)
    assert before['history'] == [row] and failures(before) == [RAW_FAILURE]
    assert lib.store.media_record(project, asset)['asset_id'] == asset
    assert not lib.receipt(project, row['id']).exists()


@pytest.mark.parametrize('route', ['delete', 'delete-with-media'])
def test_ordinary_undo_preserves_the_raw_entry_without_a_download_queue(library_594, route):
    lib = library_594
    project, row = seed_failure_projection_639(lib, siblings=[STANDALONE])
    before = copy.deepcopy(failures(lib.store.canvas(project)))

    async def run():
        async with lib.client() as client:
            deleted = await delete_failure_projection_639(lib, client, project, row, route)
            assert 'undo_id' in deleted
            assert not lib.sidecar(project, row['id']).exists()
            await cold_open(lib, client, project)
            restored = await lib.restore(client, project, deleted['undo_id'])
            assert restored.status_code == 200, restored.text
            reopened = await cold_open(lib, client, project)
            assert reopened['history'] == [row]
            assert failures(reopened) == before
            assert not lib.sidecar(project, row['id']).exists()
            assert not lib.receipt(project, row['id']).exists()

    asyncio.run(run())


@pytest.mark.parametrize('new_kind', ['failed', 'pending', 'recovered'])
def test_dirty_undo_does_not_overwrite_newer_evidence(library_594, new_kind):
    lib = library_594
    project, row = seed_failure_projection_639(lib, siblings=[STANDALONE])

    async def run():
        async with lib.client() as client:
            deleted = await delete_failure_projection_639(lib, client, project, row)
            canvas = deleted['canvas']
            newest = {**RAW_FAILURE, 'at': 40, 'error': 'independent newer failure'}
            if new_kind == 'pending':
                lib.store.begin_image_generation(project, OWNER, {'taskId': TASK, 'count': 1},
                                                  base_revision=canvas['revision'])
            else:
                update = ({'failedGenerationTasks': [STANDALONE, newest]} if new_kind == 'failed' else
                          {'recoveredGenerationTasks': [{'taskId': TASK, 'recoverTaskId': 'paid-639'}]})
                lib.store.apply_mutations(project, [{'op': 'upsert_node', 'node': {**projection_639_node(canvas), **update}}],
                                          base_revision=canvas['revision'])
            before = lib.store.canvas(project)
            restored = await lib.restore(client, project, deleted['undo_id'])
            assert restored.status_code == 200, restored.text
            assert projection_639_node(restored.json()['canvas']) == projection_639_node(before)

    asyncio.run(run())


@pytest.mark.parametrize(('history','raw_patch'), [
    ({'type': 'agent-image'}, {}), ({'type': None}, {}), ({'result_node_id': None}, {}),
    ({'task_id': None}, {}), ({'task_id': TASK + '-other'}, {}),
    ({'status': 'timeout'}, {}), ({'status': 'partial_failed'}, {}),
    ({'submission_unknown': True}, {}), ({'bound_image_poll': True}, {}),
    ({'upstream_task_id': 'paid-639'}, {}), ({'image_poll': {'slots': {'0': 'paid-639'}}}, {}),
    ({'download_generation': 'f' * 32}, {}),
    ({}, {'submissionUnknown': True}), ({}, {'retryable': True}),
    ({}, {'error': 'provider task_id: paid-639'}),
])
def test_ambiguous_or_recoverable_failure_does_not_acquire_undo_or_get_removed(library_594, history, raw_patch):
    lib = library_594
    failed = {**RAW_FAILURE, **raw_patch}
    project, row = seed_failure_projection_639(lib, history=history, owner_update={'failedGenerationTasks': [failed, STANDALONE]},
                        cross_node=False)

    async def run():
        async with lib.client() as client:
            deleted = await delete_failure_projection_639(lib, client, project, row)
            assert 'undo_id' not in deleted
            assert failures(await cold_open(lib, client, project)) == [failed, STANDALONE]

    asyncio.run(run())


@pytest.mark.parametrize('evidence', ['pending', 'recoverable', 'submission'])
def test_node_local_paid_evidence_blocks_exact_projection_cleanup(library_594, evidence):
    lib = library_594
    owner = ({'recoveredGenerationTasks': [{'taskId': 'alternate', 'recoverTaskId': TASK, 'failed': True}]}
             if evidence == 'recoverable' else {})
    project, row = seed_failure_projection_639(lib, owner_update=owner, cross_node=False)
    if evidence == 'pending':
        lib.store.begin_image_generation(project, OWNER, {'taskId': TASK, 'count': 1},
                                          base_revision=lib.store.canvas(project)['revision'])
        assert projection_639_node(lib.store.canvas(project))['pendingTasks'][0]['taskId'] == TASK
    elif evidence == 'submission':
        # An upsert with a receipted key consumes the marker; model an older saved canvas instead.
        path = lib.root / project / 'canvas.json'
        canvas = read_json_594(path)
        marker = {'idempotencyKey': 'request-639'}
        projection_639_node(canvas)['generationSubmissions'] = [marker]
        write_json_594(path, canvas)
        lib.reopen()
        assert projection_639_node(lib.store.canvas(project))['generationSubmissions'] == [marker]

    async def run():
        async with lib.client() as client:
            before = lib.store.canvas(project)
            deleted = await delete_failure_projection_639(lib, client, project, row)
            assert 'undo_id' not in deleted
            assert projection_639_node(deleted['canvas']) == projection_639_node(before)

    asyncio.run(run())


@pytest.mark.parametrize('operation', ['delete', 'restore'])
@pytest.mark.parametrize('checkpoint,committed', [('after_canvas', False), ('after_commit', True)])
def test_cold_recovery_keeps_history_and_failure_projection_in_the_same_transaction(
    library_594, monkeypatch, operation, checkpoint, committed,
):
    lib = library_594
    project, row = seed_failure_projection_639(lib, cross_node=False)

    class PowerLoss(BaseException):
        pass

    if operation == 'restore':
        undo = lib.store.delete_history_record(project, row['id'], base_revision=lib.store.canvas(project)['revision'])
        mutate, ident = lib.store.restore_history_record, undo['history_undo_id']
    else:
        mutate, ident = lib.store.delete_history_record, row['id']

    def interrupt(stage):
        if stage == checkpoint:
            raise PowerLoss

    monkeypatch.setattr(lib.store, '_original_transaction_checkpoint', interrupt)
    with pytest.raises(PowerLoss):
        mutate(project, ident, base_revision=lib.store.canvas(project)['revision'])
    lib.reopen()
    canvas = lib.store.canvas(project)
    present = committed == (operation == 'restore')
    assert canvas['history'] == ([row] if present else [])
    assert failures(canvas) == ([RAW_FAILURE] if present else [])
    assert lib.receipt(project, row['id']).exists() is not present


def test_ordinary_undo_shares_seven_day_retention(library_594):
    lib = library_594
    project, row = seed_failure_projection_639(lib, cross_node=False)

    async def run():
        async with lib.client() as client:
            deleted = await delete_failure_projection_639(lib, client, project, row)
            assert 'undo_id' in deleted
            lib.now_ms += 7 * 86_400_000 + 1
            assert failures(await cold_open(lib, client, project)) == []
            assert not lib.receipt(project, row['id']).exists()
            assert (await lib.restore(client, project, deleted['undo_id'])).status_code == 404

    asyncio.run(run())
