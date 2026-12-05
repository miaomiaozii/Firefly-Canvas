import json

import pytest

from firefly_projects import ProjectHistoryUnavailable, ProjectStore
from tests.test_project_video_generation import small_structural_mp4


@pytest.mark.parametrize('locked_stage', ['admission', 'dispatch'])
def test_history_lock_does_not_stick_after_video_canvas_write(tmp_path, monkeypatch, locked_stage):
    store = ProjectStore(tmp_path, snapshot_delay=0)
    try:
        project_id = store.create_project('video dispatch')['id']
        canvas = store.apply_mutations(project_id, [{
            'op': 'upsert_node', 'node': {'id': 'result', 'type': 'smart-image', 'images': []},
        }], base_revision=0)
        task_id = 'project_vid_dispatch'
        task = {'taskId': task_id, 'kind': 'video', 'count': 1}
        if locked_stage == 'dispatch':
            pending = store.begin_media_generation(project_id, 'result', task,
                                                   base_revision=canvas['revision'], media_kind='video')
        asset = store.import_media(project_id, small_structural_mp4(), 'result.mp4', 'video/mp4')
        outputs = [{'asset_id': asset['asset_id']}]
        record = {'id': 'generation-dispatch', 'task_id': task_id, 'status': 'succeeded', 'outputs': outputs}

        def unavailable(*args, **kwargs):
            raise ProjectHistoryUnavailable('history.json temporarily unavailable')

        store._recovery_marks[project_id] = {'file': 'canvas.json'}
        with monkeypatch.context() as locked:
            locked.setattr(store, '_load_history', unavailable)
            opened = store.canvas(project_id)
            assert opened['history_unavailable'] is True
            assert opened['_recovery'] == {'file': 'canvas.json'}
            if locked_stage == 'admission':
                pending = store.begin_media_generation(project_id, 'result', task,
                                                       base_revision=canvas['revision'], media_kind='video')
                assert pending['nodes'][0]['pendingTasks'] == [task]
                store.flush(project_id)
            else:
                assert store.mark_video_generation_dispatching(project_id, task_id)
                dispatching = store.canvas(project_id)
                assert dispatching['history_unavailable'] is True
                assert dispatching['revision'] == pending['revision']
                assert dispatching['nodes'][0]['pendingTasks'][0]['video_submission_state'] == 'dispatching'

        assert {'history_unavailable', '_recovery'}.isdisjoint(store.canvas(project_id))
        if locked_stage == 'admission':
            assert store.mark_video_generation_dispatching(project_id, task_id)
        settled = store.complete_media_generation(project_id, 'result', outputs, record,
                                                   media_kind='video', task_id=task_id, require_pending=True)
        node, = settled['nodes']
        assert not node.get('pendingTasks')
        assert node['outputKind'] == 'video'
        assert [output['asset_id'] for output in node['images']] == [asset['asset_id']]
        stored, = json.loads((tmp_path / project_id / 'history.json').read_bytes())['records']
        assert (stored['task_id'], stored['status']) == (task_id, 'succeeded')
        assert [output['asset_id'] for output in stored['outputs']] == [asset['asset_id']]
    finally:
        store.close()


def test_history_unlock_between_open_and_failure_settlement_does_not_cache_stale_flag(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path, snapshot_delay=0)
    try:
        project_id = store.create_project('video settlement')['id']
        canvas = store.apply_mutations(project_id, [{
            'op': 'upsert_node', 'node': {'id': 'result', 'type': 'smart-image'},
        }], base_revision=0)
        task_id = 'project_vid_failed'
        store.begin_media_generation(project_id, 'result', {'taskId': task_id, 'kind': 'video'},
                                     base_revision=canvas['revision'], media_kind='video')
        load_history = store._load_history

        def unavailable_once(*args, **kwargs):
            monkeypatch.setattr(store, '_load_history', load_history)
            raise ProjectHistoryUnavailable('history.json temporarily unavailable')

        monkeypatch.setattr(store, '_load_history', unavailable_once)
        failed = store.fail_media_generation(project_id, 'result', task_id, {
            'id': 'generation-failed', 'task_id': task_id, 'status': 'failed',
        }, require_pending=True)

        assert not failed['nodes'][0].get('pendingTasks')
        assert [row['status'] for row in failed['history']] == ['failed']
        assert 'history_unavailable' not in store.canvas(project_id)
    finally:
        store.close()
