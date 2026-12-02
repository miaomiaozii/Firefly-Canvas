import json
import zipfile
from concurrent.futures import ThreadPoolExecutor

import pytest

import firefly_projects
from firefly_projects import ProjectStore, ProjectStoreError, RevisionConflict


@pytest.fixture
def local_edit_store_fixture(tmp_path):
    store = ProjectStore(tmp_path / 'library', snapshot_delay=3600)
    project_id = store.create_project('Local edit receipts')['id']
    store.apply_mutations(project_id, [
        {'op': 'upsert_node', 'node': {'id': 'target', 'type': 'local-edit', 'x': 5}},
        {'op': 'upsert_node', 'node': {'id': 'other', 'type': 'smart-prompt'}},
    ], base_revision=0)
    store.flush(project_id)
    try:
        yield store, project_id
    finally:
        store.close()


def begin(store, project_id, key='key', digest='digest', revision=1):
    return store.begin_local_edit(project_id, key, digest, base_revision=revision, history={
        'id': f'history-{key}', 'type': 'local-edit', 'result_node_id': 'target', 'created_at': 42,
    })


def edit_marker(canvas):
    return next((task for node in canvas['nodes'] for task in node.get('pendingTasks', [])
                 if task.get('kind') == 'local-edit'), None)


def settle_local_edit_fixture(store, project_id, key='key', **options):
    return store.finish_local_edit(project_id, key, history={
        'id': f'history-{key}', 'type': 'local-edit', 'status': 'succeeded', 'output_asset_id': 'paid',
    }, node_fields={'output_asset_id': 'paid'}, assets={'output': {'asset_id': 'paid'}}, **options)


def test_admission_exact_replay_and_compatible_latest_target(local_edit_store_fixture):
    store, project_id = local_edit_store_fixture
    with ThreadPoolExecutor(max_workers=3) as pool:
        admissions = list(pool.map(lambda _: begin(store, project_id), range(3)))
    assert sum(item['admitted'] for item in admissions) == 1
    pending = admissions[0]['receipt']
    assert all(item['receipt'] == pending for item in admissions)
    assert pending['history']['status'] == 'running'
    assert store.lookup_local_edit(project_id, 'Key', 'digest') is None
    assert store.lookup_local_edit(project_id, 'key', 'digest') == pending
    with pytest.raises(RevisionConflict):
        store.lookup_local_edit(project_id, 'key', 'different')
    canvas = store.canvas(project_id)
    marker = edit_marker(canvas)
    assert marker and marker['created_at'] == 42
    assert marker['taskId'] == pending['history']['id']
    disk = json.loads((store.root / project_id / 'canvas.json').read_text(encoding='utf-8'))
    assert edit_marker(disk) == marker
    with pytest.raises(RevisionConflict):
        begin(store, project_id, key='new-key', revision=canvas['revision'])
    store.apply_mutations(project_id, [
        {'op': 'upsert_node', 'node': {'id': 'target', 'type': 'local-edit', 'x': 50}},
        {'op': 'upsert_node', 'node': {'id': 'other', 'type': 'smart-prompt', 'pendingTasks': [marker]}},
    ], base_revision=canvas['revision'])
    assert edit_marker(store.canvas(project_id)) == marker
    result = settle_local_edit_fixture(store, project_id, compatible=lambda latest, node: node['x'] == 50)
    assert result['node']['x'] == 50
    assert result['node']['output_asset_id'] == 'paid'
    assert edit_marker(store.canvas(project_id)) is None
    assert store.canvas(project_id)['history'] == [result['history']]
    assert begin(store, project_id)['receipt'] == result
    assert settle_local_edit_fixture(store, project_id) == result


@pytest.mark.parametrize('replace_target', [False, True])
def test_paid_result_archived_without_marker_or_compatibility(local_edit_store_fixture, replace_target):
    store, project_id = local_edit_store_fixture
    begin(store, project_id)
    canvas = store.canvas(project_id)
    if replace_target:
        store.apply_mutations(project_id, [
            {'op': 'remove_node', 'node_id': 'target'},
            {'op': 'upsert_node', 'node': {'id': 'target', 'type': 'local-edit', 'x': 90,
                                          'pendingTasks': [edit_marker(canvas)]}},
        ], base_revision=canvas['revision'])
        with pytest.raises(RevisionConflict):
            begin(store, project_id, key='new-key', revision=store.canvas(project_id)['revision'])
    result = settle_local_edit_fixture(store, project_id, compatible=lambda _, node: node['x'] != 5)
    assert result['node'] is None
    assert result['assets']['output']['asset_id'] == 'paid'
    assert store.canvas(project_id)['history'] == [result['history']]
    assert edit_marker(store.canvas(project_id)) is None
    assert 'output_asset_id' not in store.find_canvas_node(project_id, 'target')


def test_receipt_not_carried_by_export_duplicate_or_backup_restore(local_edit_store_fixture, tmp_path):
    store, project_id = local_edit_store_fixture
    begin(store, project_id)
    store.flush(project_id)  # The editable backup deliberately contains a live marker.
    duplicate = store.duplicate_project(project_id)['id']
    assert store.lookup_local_edit(duplicate, 'key', 'digest') is None
    assert edit_marker(store.canvas(duplicate)) is None
    package = tmp_path / 'portable.fly'
    store.export_fly_to(project_id, package)
    with zipfile.ZipFile(package) as archive:
        assert all('receipt' not in name for name in archive.namelist())
        assert edit_marker(json.loads(archive.read('canvas.json'))) is None
    store.restore_from_backup(project_id, 'canvas.json')
    assert edit_marker(store.canvas(project_id)) is None
    result = settle_local_edit_fixture(store, project_id, compatible=lambda *_: True)
    assert result['node'] is None
    assert store.lookup_local_edit(project_id, 'key', 'digest') == result


@pytest.mark.parametrize('restore', ['version', 'project'])
def test_restoring_same_id_never_reactivates_local_edit_ownership(local_edit_store_fixture, restore):
    store, project_id = local_edit_store_fixture
    begin(store, project_id)
    if restore == 'version':
        version = store.list_project_versions(project_id)[0]
        assert edit_marker(store.get_project_version(project_id, version['id'])['canvas'])
        store.restore_project_version(project_id, version['id'])
    else:
        store.trash_project(project_id)
        store.restore_project(project_id)
    assert edit_marker(store.canvas(project_id)) is None
    result = settle_local_edit_fixture(store, project_id, compatible=lambda *_: True)
    assert result['node'] is None
    assert result['assets']['output']['asset_id'] == 'paid'


def test_admission_flush_failure_rolls_back_before_submit(local_edit_store_fixture, monkeypatch):
    store, project_id = local_edit_store_fixture
    real_flush = store.flush

    def bad_flush(*args, **kwargs):
        real_flush(*args, **kwargs)
        if edit_marker(store.canvas(project_id)):
            raise OSError('post-replace admission flush failure')

    with monkeypatch.context() as faults:
        faults.setattr(store, 'flush', bad_flush)
        with pytest.raises(OSError):
            begin(store, project_id)
    assert store.lookup_local_edit(project_id, 'key', 'digest') is None
    assert edit_marker(store.canvas(project_id)) is None
    assert begin(store, project_id)['admitted']


@pytest.mark.parametrize('failure_point', ['history.json', 'canvas.json', 'receipt'])
def test_repair_known_terminal_intent_on_restart(local_edit_store_fixture, monkeypatch, failure_point):
    store, project_id = local_edit_store_fixture
    begin(store, project_id)
    write = firefly_projects._write_json_atomic

    def interrupted(path, data, **kwargs):
        if path.name == failure_point or (failure_point == 'receipt' and
                any(record.get('state') == 'terminal' for record in data.get('receipts', {}).values())):
            raise OSError('terminal commit interrupted')
        return write(path, data, **kwargs)

    with monkeypatch.context() as faults:
        faults.setattr(firefly_projects, '_write_json_atomic', interrupted)
        with pytest.raises(OSError):
            settle_local_edit_fixture(store, project_id, compatible=lambda *_: True)
    restarted = ProjectStore(store.root)
    try:
        assert restarted.recover_interrupted_local_edits() == 1
        assert restarted.recover_interrupted_local_edits() == 0
        receipt = restarted.lookup_local_edit(project_id, 'key', 'digest')
        assert receipt['history']['status'] == 'succeeded'
        assert receipt['node']['output_asset_id'] == 'paid'
        assert restarted.canvas(project_id)['history'] == [receipt['history']]
        assert edit_marker(restarted.canvas(project_id)) is None
    finally:
        restarted.close()


@pytest.mark.parametrize('replay', ['lookup', 'begin'])
def test_replay_repairs_terminal_intent_only_for_exact_digest(local_edit_store_fixture, monkeypatch, replay):
    store, project_id = local_edit_store_fixture
    begin(store, project_id)
    with monkeypatch.context() as faults:
        def fail_history(_):
            raise OSError('terminal projection interrupted')

        faults.setattr(store, '_persist_history', fail_history)
        with pytest.raises(OSError):
            settle_local_edit_fixture(store, project_id, compatible=lambda *_: True)
    path = store.root / project_id / firefly_projects.LOCAL_EDIT_RECEIPTS_NAME
    assert json.loads(path.read_text(encoding='utf-8'))['receipts']['key']['state'] == 'settling'
    with pytest.raises(RevisionConflict):
        store.lookup_local_edit(project_id, 'key', 'wrong')
    assert json.loads(path.read_text(encoding='utf-8'))['receipts']['key']['state'] == 'settling'
    if replay == 'begin':
        response = begin(store, project_id)
        assert not response['admitted']
        receipt = response['receipt']
    else:
        receipt = store.lookup_local_edit(project_id, 'key', 'digest')
    assert receipt['node']['output_asset_id'] == 'paid'
    assert store.canvas(project_id)['history'] == [receipt['history']]
    assert edit_marker(store.canvas(project_id)) is None
    assert json.loads(path.read_text(encoding='utf-8'))['receipts']['key']['state'] == 'terminal'


def test_terminal_retention_keeps_active_receipts_and_does_not_refresh_replays(local_edit_store_fixture):
    store, project_id = local_edit_store_fixture
    revision = store.canvas(project_id)['revision']
    store.apply_mutations(project_id, [
        {'op': 'upsert_node', 'node': {'id': node_id, 'type': 'local-edit'}}
        for node_id in ('active', 'late')
    ], base_revision=revision)
    for node_id in ('active', 'late'):
        store.begin_local_edit(project_id, node_id, 'digest', base_revision=store.canvas(project_id)['revision'],
                               history={'id': f'history-{node_id}', 'result_node_id': node_id, 'created_at': 1})
    for index in range(65):
        key = f'expired-{index}'
        assert begin(store, project_id, key=key, revision=store.canvas(project_id)['revision'])['admitted']
        settle_local_edit_fixture(store, project_id, key=key)
        if index == 63:
            assert store.lookup_local_edit(project_id, 'expired-0', 'digest')['history']['status'] == 'succeeded'
    settle_local_edit_fixture(store, project_id, key='late')

    restarted = ProjectStore(store.root)
    try:
        path = store.root / project_id / firefly_projects.LOCAL_EDIT_RECEIPTS_NAME
        records = json.loads(path.read_text(encoding='utf-8'))['receipts']
        assert set(records) == {'active', 'late', *(f'expired-{index}' for index in range(2, 65))}
        assert restarted.lookup_local_edit(project_id, 'active', 'digest')['history']['status'] == 'running'
        assert restarted.lookup_local_edit(project_id, 'late', 'digest')['history']['status'] == 'succeeded'
        assert restarted.lookup_local_edit(project_id, 'expired-0', 'digest') is None
        assert any(item['id'] == 'history-expired-0' for item in restarted.canvas(project_id)['history'])
        replay = restarted.begin_local_edit(project_id, 'expired-0', 'digest',
                                            base_revision=restarted.canvas(project_id)['revision'],
                                            history={'id': 'new-task', 'result_node_id': 'target', 'created_at': 2})
        assert replay['admitted'] and replay['receipt']['history']['id'] == 'new-task'
    finally:
        restarted.close()


def test_restart_skips_corrupt_receipts_and_repairs_other_projects(local_edit_store_fixture):
    store, project_id = local_edit_store_fixture
    begin(store, project_id)
    broken = store.create_project('Broken local edit records')['id']
    path = store.root / broken / firefly_projects.LOCAL_EDIT_RECEIPTS_NAME
    path.write_text(json.dumps({'receipts': {'broken': {
        'digest': 'digest', 'task_id': 'history-broken', 'node_id': 'target', 'state': 'running', 'receipt': {},
    }}}), encoding='utf-8')
    restarted = ProjectStore(store.root)
    try:
        assert restarted.recover_interrupted_local_edits() == 1
        with pytest.raises(ProjectStoreError):
            restarted.lookup_local_edit(broken, 'new', 'digest')
        assert restarted.lookup_local_edit(project_id, 'key', 'digest')['history']['submission_unknown'] is True
    finally:
        restarted.close()


def test_restart_finds_unknown_request_without_node_marker(local_edit_store_fixture):
    store, project_id = local_edit_store_fixture
    begin(store, project_id)
    store.apply_mutations(project_id, [{'op': 'remove_node', 'node_id': 'target'}],
                          base_revision=store.canvas(project_id)['revision'])
    store.flush(project_id)
    restarted = ProjectStore(store.root)
    try:
        assert restarted.recover_interrupted_local_edits() == 1
        assert restarted.recover_interrupted_local_edits() == 0
        receipt = restarted.lookup_local_edit(project_id, 'key', 'digest')
        assert receipt['failure']['detail']['code'] == 'local_edit_submission_unknown'
        assert receipt['failure']['detail']['submission_unknown'] is True
        assert receipt['history']['status'] == 'failed'
        assert receipt['history']['code'] == 'local_edit_submission_unknown'
        assert restarted.canvas(project_id)['history'] == [receipt['history']]
        assert restarted.find_canvas_node(project_id, 'target') is None
    finally:
        restarted.close()
