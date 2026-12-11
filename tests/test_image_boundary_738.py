"""#738: registered image replacement is scoped to pre-batch occurrences."""
import json
import shutil
from contextlib import closing

import pytest

from app.services import agent_ops_delta, agent_ops_store
from app.services.agent_ops_journal import AgentOpsJournal, record_sides
from app.services.agent_ops_undo import undo_ops
from firefly_opsdb import OpsDb
from firefly_projects import ProjectStore
from tests.image_test_support import open_canvas_asset, rgba_png


NODE = 'result-738'
BROWSER = 'project_img_browser_738'
AGENT = 'agent_img_peer_738'
VIDEO = 'project_vid_browser_738'


def _boundary_canvas_738(store, pid):
    return store.open_project(pid)['canvas']


def _boundary_node_738(canvas, node_id=NODE):
    return next(node for node in canvas['nodes'] if node['id'] == node_id)


def _boundary_history_738(canvas, task_id):
    record, = [row for row in canvas['history'] if row.get('task_id') == task_id]
    return record


def _upsert(store, pid, *nodes):
    return store.apply_mutations(pid, [{'op': 'upsert_node', 'node': node} for node in nodes],
                                 base_revision=_boundary_canvas_738(store, pid)['revision'])


def _boundary_image_738(store, pid, red, output_id=None):
    asset = store.import_media(pid, rgba_png((red, 40, 80, 255)), f'{red}.png', 'image/png',
                               {'type': 'online_generation'})
    item = {'asset_id': asset['asset_id'], 'kind': 'image'}
    if output_id is not None:
        item['output_id'] = output_id
    return item


def _occurrence_ids(items):
    return [item.get('output_id') for item in items]


def _tombstone_ids(owner):
    return [item['deleted_output_id'] for item in owner['deletedOutputTombstones']]


def _boundary_video_738(store, pid):
    def box(kind, payload):
        return (len(payload) + 8).to_bytes(4, 'big') + kind + payload

    ftyp = box(b'ftyp', b'isom\x00\x00\x02\x00isomiso2avc1mp41')
    hdlr = box(b'hdlr', b'\x00' * 8 + b'vide' + b'\x00' * 4)
    data = ftyp + box(b'moov', box(b'trak', box(b'mdia', hdlr))) + box(b'mdat', b'\x00')
    asset = store.import_media(pid, data, 'output.mp4', 'video/mp4')
    return {'asset_id': asset['asset_id'], 'kind': 'video'}


def _register(store, pid, task_id, kind='image', count=1):
    task = {'taskId': task_id, 'kind': kind, 'count': count, 'referenceAssetIds': []}
    if kind == 'video':
        task['video_submission_state'] = 'registered'
    return store.begin_media_generation(pid, NODE, task, base_revision=_boundary_canvas_738(store, pid)['revision'],
                                        media_kind=kind)


def _complete(store, pid, task_id, outputs, *, kind='image', partial=False):
    record = {'id': f'history-{task_id}', 'task_id': task_id, 'result_node_id': NODE,
              'type': f'online-{kind}', 'status': 'running' if partial else 'succeeded', 'outputs': outputs}
    return store.complete_media_generation(pid, NODE, outputs, record, task_id=task_id, media_kind=kind,
                                           require_pending=True, partial=partial)


def test_image_boundary_handoff_prefers_image_over_video_and_local_edit(tmp_path):
    with closing(ProjectStore(tmp_path / 'projects', snapshot_delay=0)) as store:
        pid = store.create_project('Offline mixed boundary handoff 738')['id']
        prior = _boundary_image_738(store, pid, 11, 'output-' + 'a' * 32)
        _upsert(store, pid, {'id': NODE, 'type': 'smart-image', 'images': [prior]})
        _register(store, pid, BROWSER)
        _register(store, pid, VIDEO, kind='video')
        marker = {'taskId': 'local-edit-738', 'kind': 'local-edit', 'count': 1}
        # A local-edit marker cannot be admitted on a smart-image node; seed the mixed pending state.
        with store._lock:
            store._append_local_edit_marker(_boundary_node_738(store._canvases[pid]), marker)
        registered = _register(store, pid, AGENT)
        tasks = _boundary_node_738(registered)['pendingTasks']
        assert [task['taskId'] for task in tasks] == [BROWSER, VIDEO, marker['taskId'], AGENT]
        assert tasks[0]['imageReplacementBoundary'] == [prior['output_id']]

        handed_off = store.cancel_image_generation(
            pid, NODE, BROWSER, {'id': f'history-{BROWSER}', 'task_id': BROWSER, 'result_node_id': NODE},
        )

        tasks = _boundary_node_738(handed_off)['pendingTasks']
        assert [task['taskId'] for task in tasks] == [VIDEO, marker['taskId'], AGENT]
        assert {task['taskId']: task['imageReplacementBoundary'] for task in tasks
                if 'imageReplacementBoundary' in task} == {AGENT: [prior['output_id']]}


def test_registered_video_terminal_keeps_browser_partial(tmp_path):
    with closing(ProjectStore(tmp_path / 'projects', snapshot_delay=0)) as store:
        pid = store.create_project('Offline image/video boundary 738')['id']
        prior = _boundary_image_738(store, pid, 11)
        partial = _boundary_image_738(store, pid, 22, 'output-' + 'a' * 32)
        final = _boundary_image_738(store, pid, 33, 'output-' + 'b' * 32)
        video = _boundary_video_738(store, pid)
        _upsert(store, pid, {'id': NODE, 'type': 'smart-image', 'images': [prior]})

        _register(store, pid, BROWSER, count=2)
        published = _complete(store, pid, BROWSER, [partial], partial=True)
        assert [item['asset_id'] for item in _boundary_node_738(published)['images']] == [
            prior['asset_id'], partial['asset_id'],
        ]
        registered = _register(store, pid, VIDEO, kind='video')
        assert {task['taskId'] for task in _boundary_node_738(registered)['pendingTasks']} == {BROWSER, VIDEO}

        after_video = _complete(store, pid, VIDEO, [video], kind='video')
        assert _boundary_history_738(after_video, VIDEO)['status'] == 'succeeded'
        assert _boundary_history_738(after_video, BROWSER)['outputs'][0]['output_id'] == partial['output_id']
        assert [task['taskId'] for task in _boundary_node_738(after_video)['pendingTasks']] == [BROWSER]
        assert {item['asset_id'] for item in _boundary_node_738(after_video)['images']} == {
            partial['asset_id'], video['asset_id'],
        }, 'video terminal may replace old media, not the already-published Browser partial'

        settled = _complete(store, pid, BROWSER, [partial, final])
        assert not _boundary_node_738(settled).get('pendingTasks')
        assert {item['asset_id'] for item in _boundary_node_738(settled)['images']} == {
            partial['asset_id'], final['asset_id'], video['asset_id'],
        }
        assert _occurrence_ids(_boundary_history_738(settled, BROWSER)['outputs']) == [
            partial['output_id'], final['output_id'],
        ]


def test_standalone_registered_video_still_replaces_old_media(tmp_path):
    with closing(ProjectStore(tmp_path / 'projects', snapshot_delay=0)) as store:
        pid = store.create_project('Offline standalone video 738')['id']
        prior = _boundary_image_738(store, pid, 11)
        video = _boundary_video_738(store, pid)
        _upsert(store, pid, {'id': NODE, 'type': 'smart-image', 'images': [prior]})
        _register(store, pid, VIDEO, kind='video')

        settled = _complete(store, pid, VIDEO, [video], kind='video')

        assert [item['asset_id'] for item in _boundary_node_738(settled)['images']] == [video['asset_id']]
        assert not _boundary_node_738(settled).get('pendingTasks')


@pytest.mark.parametrize('legacy_ids', [False, True], ids=['explicit-ids', 'legacy-no-ids'])
def test_first_image_terminal_removes_only_the_recorded_occurrences(tmp_path, legacy_ids):
    root = tmp_path / 'projects'
    with closing(ProjectStore(root, snapshot_delay=0)) as store:
        pid = store.create_project('Offline scoped image replacement 738')['id']
        asset = _boundary_image_738(store, pid, 11)
        old = [dict(asset) if legacy_ids else dict(asset, output_id='output-' + key * 32) for key in 'ab']
        independent = dict(asset, output_id='output-' + 'c' * 32)
        agent_partial = dict(asset, output_id='output-' + 'd' * 32)
        browser_output = _boundary_image_738(store, pid, 22, 'output-' + 'e' * 32)
        agent_final = _boundary_image_738(store, pid, 33, 'output-' + 'f' * 32)
        next_output = _boundary_image_738(store, pid, 44, 'output-' + '1' * 32)
        _upsert(store, pid, {'id': NODE, 'type': 'smart-image', 'images': old})
        assert _occurrence_ids(_boundary_node_738(_boundary_canvas_738(store, pid))['images']) == _occurrence_ids(old)

        registered = _register(store, pid, BROWSER)
        old_ids = _occurrence_ids(_boundary_node_738(registered)['images'])
        assert all(old_ids) and len(set(old_ids)) == len(old) == 2
        if not legacy_ids:
            assert old_ids == _occurrence_ids(old)
        current = _boundary_node_738(registered)
        current['images'].append(independent)
        _upsert(store, pid, current)
        _register(store, pid, AGENT, count=2)
        _complete(store, pid, AGENT, [agent_partial], partial=True)
        store.flush(pid)

    with closing(ProjectStore(root, snapshot_delay=0)) as store:
        reopened = _boundary_canvas_738(store, pid)
        peer_ids = {independent['output_id'], agent_partial['output_id']}
        assert sorted(_occurrence_ids(_boundary_node_738(reopened)['images'])) == sorted([*old_ids, *peer_ids])
        assert {task['taskId'] for task in _boundary_node_738(reopened)['pendingTasks']} == {BROWSER, AGENT}

        settled = _complete(store, pid, BROWSER, [browser_output])
        assert set(_occurrence_ids(_boundary_node_738(settled)['images'])) == peer_ids | {browser_output['output_id']}
        assert _occurrence_ids(_boundary_history_738(settled, BROWSER)['outputs']) == [browser_output['output_id']]
        assert _occurrence_ids(_boundary_history_738(settled, AGENT)['outputs']) == [agent_partial['output_id']]

        peer_settled = _complete(store, pid, AGENT, [agent_partial, agent_final])
        expected = peer_ids | {browser_output['output_id'], agent_final['output_id']}
        assert sorted(_occurrence_ids(_boundary_node_738(peer_settled)['images'])) == sorted(expected)
        assert not _boundary_node_738(peer_settled).get('pendingTasks')

        next_batch = BROWSER + '_next'
        _register(store, pid, next_batch)
        assert _occurrence_ids(_boundary_node_738(_complete(store, pid, next_batch, [next_output]))['images']) == [
            next_output['output_id'],
        ]


def test_scoped_legacy_id_and_exact_delete_tombstone_are_not_asset_wide(tmp_path):
    with closing(ProjectStore(tmp_path / 'projects', snapshot_delay=0)) as store:
        pid = store.create_project('Offline exact occurrence deletion 738')['id']
        asset = _boundary_image_738(store, pid, 11)
        partial = dict(asset, output_id='output-' + 'a' * 32)
        copied = dict(asset, output_id='output-' + 'b' * 32)
        fresh = dict(asset, output_id='output-' + 'c' * 32)
        _upsert(store, pid, {'id': NODE, 'type': 'smart-image', 'images': [asset]},
                {'id': 'copy', 'type': 'smart-image', 'images': [copied]})
        started = _register(store, pid, BROWSER, count=2)
        old_id, = _occurrence_ids(_boundary_node_738(started)['images'])
        assert old_id and old_id not in _occurrence_ids([partial, copied, fresh])
        initial = _complete(store, pid, BROWSER, [partial], partial=True)

        deleted = store.delete_generated_original(
            pid, asset['asset_id'], base_revision=initial['revision'], history_id=_boundary_history_738(initial, BROWSER)['id'],
            output_id=partial['output_id'], output_index=0,
        )['canvas']
        assert _occurrence_ids(_boundary_node_738(deleted)['images']) == [old_id]
        assert _boundary_node_738(deleted, 'copy')['images'] == [copied]
        deleted_history = _boundary_history_738(deleted, BROWSER)
        assert not deleted_history['outputs']
        assert _tombstone_ids(deleted_history) == [partial['output_id']]
        assert _tombstone_ids(_boundary_node_738(deleted)) == [partial['output_id']]

        settled = _complete(store, pid, BROWSER, [partial, fresh])
        assert _occurrence_ids(_boundary_node_738(settled)['images']) == [fresh['output_id']]
        assert _boundary_node_738(settled, 'copy')['images'] == [copied]
        assert _occurrence_ids(_boundary_history_738(settled, BROWSER)['outputs']) == [fresh['output_id']]
        assert _tombstone_ids(_boundary_history_738(settled, BROWSER)) == [partial['output_id']]


def test_boundary_id_backfill_causes_clean_raw_agent_inverse_conflict(tmp_path):
    with closing(ProjectStore(tmp_path / 'projects', snapshot_delay=0)) as store:
        pid = store.create_project('Offline raw Agent inverse 738')['id']
        existing = _boundary_image_738(store, pid, 11)
        browser_output = _boundary_image_738(store, pid, 22, 'output-' + 'a' * 32)
        db = OpsDb(store.root)
        op_id = 'agent-create-738'
        with closing(AgentOpsJournal(store, db)) as journal:
            with journal.mutation(pid) as operation:
                before = _boundary_canvas_738(store, pid)
                _upsert(store, pid,
                        {'id': NODE, 'type': 'smart-image', 'images': [existing], 'pending': 0, 'running': False},
                        {'id': 'companion', 'type': 'text'})
                delta = agent_ops_delta.build_delta(before, _boundary_canvas_738(store, pid))
                old, new = record_sides(delta)
                operation.register({
                    'op_id': op_id, 'turn_id': None, 'agent_node_id': 'agent', 'tool': 'test', 'args': {},
                    'before': old, 'after': new, 'touched_node_ids': agent_ops_delta.touched_node_ids(delta),
                    'created_at': '2026-01-01', 'irreversible_effects': [], 'undone': False,
                }, delta)
            store.flush(pid)
            assert operation.result()['status'] == 'settled'

            started = _register(store, pid, BROWSER)
            old_id, = _occurrence_ids(_boundary_node_738(started)['images'])
            assert old_id
            store.cancel_image_generation(
                pid, NODE, BROWSER, {'id': 'cancel-738', 'task_id': BROWSER, 'result_node_id': NODE},
            )

            def clean_conflict():
                store.flush(pid)
                path = store.root / pid / 'canvas.json'
                disk = path.read_bytes()
                canvas = _boundary_canvas_738(store, pid)
                result = undo_ops(store, pid, op_id=op_id)
                assert result['status'] == 'conflict'
                conflict, = result['conflicts']
                assert conflict['node_id'] == NODE and conflict['op_id'] == op_id
                assert 'images' in conflict['changed_fields']
                assert _boundary_canvas_738(store, pid) == canvas
                assert _boundary_node_738(canvas, 'companion')['type'] == 'text'
                assert path.read_bytes() == disk
                assert not agent_ops_store.get_operation(db, pid, op_id)['undone']
                return conflict

            assert clean_conflict()['changed_fields'] == ['images']
            second = BROWSER + '_next'
            _register(store, pid, second)
            _complete(store, pid, second, [browser_output])
            clean_conflict()
            assert _occurrence_ids(_boundary_node_738(_boundary_canvas_738(store, pid))['images']) == [browser_output['output_id']]


def _overlap_agent_write(store, pid, journal, op_id, parent, action):
    with journal.mutation(pid) as operation:
        before = _boundary_canvas_738(store, pid)
        canvas = action()
        delta = agent_ops_delta.build_delta(before, canvas)
        old, new = record_sides(delta)
        operation.register({
            'op_id': op_id, 'parent_op_id': parent, 'turn_id': None,
            'agent_node_id': 'actor', 'tool': 'generate.trigger', 'args': {},
            'before': old, 'after': new, 'touched_node_ids': agent_ops_delta.touched_node_ids(delta),
            'created_at': '2026-01-01', 'irreversible_effects': [], 'undone': False,
        }, delta)
    store.flush(pid)
    assert operation.result()['status'] == 'settled'
    return canvas


@pytest.fixture(scope='module')
def paid_browser_partial_738(tmp_path_factory):
    root = tmp_path_factory.mktemp('terminal-prefix-738')
    coordinates = (222, 263)
    parent_id = 'trigger-738'
    with closing(ProjectStore(root, snapshot_delay=0)) as store:
        pid = store.create_project('Offline terminal overlap 738')['id']
        outputs = [
            _boundary_image_738(store, pid, red, 'output-' + key * 32)
            for red, key in ((22, 'b'), (11, 'a'), (33, 'c'))
        ]

        def admit_agent():
            _upsert(store, pid, {'id': NODE, 'type': 'smart-image', 'x': coordinates[0], 'y': coordinates[1]})
            return _register(store, pid, AGENT)

        with closing(AgentOpsJournal(store, OpsDb(root))) as journal:
            _overlap_agent_write(store, pid, journal, parent_id, None, admit_agent)
        _register(store, pid, BROWSER, count=2)
        _complete(store, pid, BROWSER, outputs[:1], partial=True)
        store.flush(pid)

    return root, pid, outputs, coordinates, parent_id


@pytest.mark.parametrize(('first', 'browser_status'), [
    pytest.param('agent', 'cancelled', id='agent-before-browser-cancel'),
    pytest.param('agent', 'partial_failed', id='agent-before-browser-failure'),
    pytest.param('browser', 'partial_failed', id='browser-failure-before-agent'),
])
def test_registered_image_writer_terminal_preserves_paid_overlap(tmp_path, paid_browser_partial_738, first, browser_status):
    prefix, pid, (b1, a1, next_output), coordinates, parent_id = paid_browser_partial_738
    # Each ordering starts from its own copy of the same durably published partial and journal.
    root = shutil.copytree(prefix, tmp_path / 'projects')
    with closing(ProjectStore(root, snapshot_delay=0)) as store:
        directory = root / pid
        assert b1['asset_id'] != a1['asset_id']
        b1_id, a1_id, next_id = _occurrence_ids([b1, a1, next_output])
        child_id = 'agent-terminal-738'
        db = OpsDb(root)

        def snapshots():
            disk = json.loads((directory / 'canvas.json').read_text(encoding='utf-8'))
            return _boundary_canvas_738(store, pid), disk

        def assert_node(images, pending):
            for canvas in snapshots():
                node = _boundary_node_738(canvas)
                assert _occurrence_ids(node['images']) == images
                assert {task['taskId'] for task in node.get('pendingTasks', [])} == pending
                assert (node['x'], node['y']) == coordinates

        def assert_archived(task_id, status, asset, red):
            live = _boundary_history_738(_boundary_canvas_738(store, pid), task_id)
            history = json.loads((directory / 'history.json').read_text(encoding='utf-8'))['records']
            disk = _boundary_history_738({'history': history}, task_id)
            for record in (live, disk):
                assert record['status'] == status and record['result_node_id'] == NODE
                assert _occurrence_ids(record['outputs']) == [asset['output_id']]
                output, = record['outputs']
                assert output['asset_id'] == asset['asset_id']
            assert live['id'] == disk['id']
            with open_canvas_asset(store, pid, asset['asset_id']) as image:
                assert image.convert('RGB').getpixel((0, 0)) == (red, 40, 80)

        assert_node([b1_id], {AGENT, BROWSER})
        assert_archived(BROWSER, 'running', b1, 22)
        with closing(AgentOpsJournal(store, db)) as journal:
            def finish_agent():
                canvas = _overlap_agent_write(
                    store, pid, journal, child_id, parent_id, lambda: _complete(store, pid, AGENT, [a1]),
                )
                assert _occurrence_ids(_boundary_node_738(canvas)['images']) == [b1_id, a1_id]
                assert_archived(AGENT, 'succeeded', a1, 11)
                records = agent_ops_store.list_operations(db, pid)
                assert {record['op_id'] for record in records} == {parent_id, child_id}
                child, = [record for record in records if record.get('parent_op_id') == parent_id]
                assert child['agent_node_id'] == 'actor' and child['tool'] == 'generate.trigger'
                before, = [change for change in child['before'] if change['id'] == NODE and change['path'] == ['images']]
                after, = [change for change in child['after'] if change['id'] == NODE and change['path'] == ['images']]
                assert _occurrence_ids(before['before']['value']) == [b1_id]
                assert _occurrence_ids(after['after']['value']) == [b1_id, a1_id]

            if first == 'agent':
                finish_agent()
                assert_node([b1_id, a1_id], {BROWSER})
                assert_archived(BROWSER, 'running', b1, 22)

            record = {'id': f'history-{BROWSER}', 'task_id': BROWSER, 'result_node_id': NODE,
                      'type': 'online-image', 'status': browser_status}
            if browser_status == 'cancelled':
                store.cancel_image_generation(pid, NODE, BROWSER, record)
            else:
                store.fail_image_generation(
                    pid, NODE, BROWSER, {**record, 'outputs': [b1]}, images=[b1], require_pending=True,
                )
            store.flush(pid)
            assert_archived(BROWSER, browser_status, b1, 22)

            if first == 'browser':
                assert_node([b1_id], {AGENT})
                finish_agent()

            assert b1_id != a1_id
            assert_node([b1_id, a1_id], set())
            before_undo = snapshots()
            undo = undo_ops(store, pid, op_id=parent_id)
            assert undo['status'] == 'conflict' and not undo['reverted']
            assert snapshots() == before_undo

            next_task = BROWSER + '_next'
            _register(store, pid, next_task)
            _complete(store, pid, next_task, [next_output])
            store.flush(pid)
            assert next_id not in {b1_id, a1_id}
            assert_node([next_id], set())
            assert_archived(next_task, 'succeeded', next_output, 33)
            assert_archived(BROWSER, browser_status, b1, 22)
            assert_archived(AGENT, 'succeeded', a1, 11)


def test_cold_legacy_pending_without_boundary_appends(tmp_path):
    root = tmp_path / 'projects'
    with closing(ProjectStore(root, snapshot_delay=0)) as store:
        pid = store.create_project('Offline old pending snapshot 738')['id']
        visible = [_boundary_image_738(store, pid, red, 'output-' + key * 32) for red, key in ((11, 'a'), (22, 'b'))]
        fresh = _boundary_image_738(store, pid, 33, 'output-' + 'c' * 32)
        _upsert(store, pid, {'id': NODE, 'type': 'smart-image', 'images': visible})
        store.flush(pid)

    # A pre-boundary canvas cannot prove which of its visible occurrences were present at registration.
    path = root / pid / 'canvas.json'
    snapshot = json.loads(path.read_text(encoding='utf-8'))
    _boundary_node_738(snapshot).update({
        'pending': 1, 'running': False, '_generationBatchApplied': False,
        'pendingTasks': [{'taskId': BROWSER, 'kind': 'image', 'count': 1, 'referenceAssetIds': [],
                          'imageOutputPublication': {'replacePrior': True, 'outputIds': []}}],
    })
    path.write_text(json.dumps(snapshot), encoding='utf-8')

    with closing(ProjectStore(root, snapshot_delay=0)) as store:
        opened = _boundary_canvas_738(store, pid)
        assert [task['taskId'] for task in _boundary_node_738(opened)['pendingTasks']] == [BROWSER]
        settled = _complete(store, pid, BROWSER, [fresh])
        assert _occurrence_ids(_boundary_node_738(settled)['images']) == _occurrence_ids([*visible, fresh])
        assert _occurrence_ids(_boundary_history_738(settled, BROWSER)['outputs']) == [fresh['output_id']]
        assert not _boundary_node_738(settled).get('pendingTasks')
