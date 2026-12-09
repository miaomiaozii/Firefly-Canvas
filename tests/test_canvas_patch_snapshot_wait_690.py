"""PATCH reports a save without waiting for snapshots outside its response window (#690)."""
import time
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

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
                'revision': canvas['revision'],
                'saved_revision': canvas['saved_revision'],
                'saved': saved,
                'save_state': expected_state,
            }
    finally:
        store.close()
