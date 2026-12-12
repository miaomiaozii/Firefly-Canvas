"""PATCH reports a save without waiting for snapshots outside its response window (#690)."""
import asyncio
import threading
import time
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

import firefly_projects
import main
from firefly_projects import ProjectStore


@pytest.mark.parametrize(
    ('delay', 'saved'),
    [(0, False), (0.05, True), (60, False)],
    ids=['not-scheduled', 'within-window', 'beyond-window'],
)
def test_patch_only_waits_for_a_snapshot_within_its_window(tmp_path, monkeypatch, delay, saved):
    store = ProjectStore(tmp_path / 'projects', snapshot_delay=delay)
    monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', store)
    try:
        project_id = store.create_project('Snapshot wait')['id']
        path = f'/api/project-library/{project_id}'
        origin = 'http://127.0.0.1:3346'
        with closing(TestClient(main.app, base_url=origin, headers={'Origin': origin})) as client:
            initial = client.get(f'{path}/save-status')
            assert initial.status_code == 200
            previous_revision = initial.json()['revision']
            started = time.monotonic()
            response = client.patch(f'{path}/canvas', json={
                'base_revision': previous_revision,
                'mutations': [{'op': 'upsert_node', 'node': {
                    'id': 'prompt-690', 'type': 'prompt', 'x': 0, 'y': 0,
                }}],
            })
            elapsed = time.monotonic() - started
            assert response.status_code == 200, response.text
            canvas = response.json()
            assert canvas['revision'] > previous_revision
            assert canvas['saved'] is saved
            assert canvas['saved_revision'] == (canvas['revision'] if saved else previous_revision)
            expected_state = 'saved' if saved else 'saving'
            assert canvas['save_state'] == expected_state
            if not saved:
                # Allow substantial contention without accepting the old 1.9 s wait.
                assert elapsed < 1.5, f'PATCH took {elapsed:.3f} s with snapshot delay {delay}'
            status = client.get(f'{path}/save-status')
            assert status.status_code == 200
            assert status.json() == {
                'project_id': project_id,
                'epoch': canvas['epoch'],
                'revision': canvas['revision'],
                'saved_revision': canvas['saved_revision'],
                'saved': saved,
                'save_state': expected_state,
            }
    finally:
        store.close()


def test_patch_waits_for_a_snapshot_that_has_started_writing(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path / 'projects', snapshot_delay=0.05)
    monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', store)
    writing = threading.Event()
    release = threading.Event()
    try:
        project_id = store.create_project('Snapshot in progress')['id']
        canvas_path = store.root / project_id / 'canvas.json'
        write_atomic = firefly_projects._write_json_atomic
        broadcast = main.manager.broadcast_canvas_updated

        def pause_canvas_write(path, *args, **kwargs):
            if path == canvas_path:
                writing.set()
                assert release.wait(8), 'test did not release the snapshot writer'
            return write_atomic(path, *args, **kwargs)

        async def broadcast_during_flush(*args, **kwargs):
            await broadcast(*args, **kwargs)
            # Enter the PATCH wait after the timer has started writing under the store lock.
            assert await asyncio.to_thread(writing.wait, 5), 'snapshot did not start writing'
            asyncio.get_running_loop().call_later(0.25, release.set)

        monkeypatch.setattr(firefly_projects, '_write_json_atomic', pause_canvas_write)
        monkeypatch.setattr(main.manager, 'broadcast_canvas_updated', broadcast_during_flush)
        path = f'/api/project-library/{project_id}'
        origin = 'http://127.0.0.1:3346'
        with closing(TestClient(main.app, base_url=origin, headers={'Origin': origin})) as client:
            response = client.patch(f'{path}/canvas', json={
                'base_revision': 0,
                'mutations': [{'op': 'upsert_node', 'node': {
                    'id': 'slow-snapshot-690', 'type': 'prompt', 'x': 0, 'y': 0,
                }}],
            })
        assert response.status_code == 200, response.text
        canvas = response.json()
        assert release.is_set()
        assert canvas['saved'] is True
        assert canvas['saved_revision'] == canvas['revision'] > 0
        assert canvas['save_state'] == 'saved'
    finally:
        release.set()
        store.close()
