import json
import os
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import main
from firefly_projects import ProjectStore


PAYLOADS = ('canvas.json', 'canvas.json.bak-3', 'project.json.bak', 'media/original.png',
            'ops.db', 'history.json', 'unknown/user-notes.txt', 'trash/archive.bin',
            'agent-events/notes.txt', 'agent-events/artifact.jsonl', 'trash.json')


@pytest.fixture
def trash_library(tmp_path, monkeypatch):
    with closing(ProjectStore(tmp_path / 'library', snapshot_delay=3600)) as store:
        monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', store)
        with TestClient(main.app, base_url='http://127.0.0.1',
                        headers={'Origin': 'http://127.0.0.1'}) as client:
            yield store, client


def trash_snapshot(directory):
    return {path.relative_to(directory).as_posix(): path.read_bytes()
            for path in directory.rglob('*') if path.is_file()}


def seed_recoverable_bytes(directory, relative):
    path = directory / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    blob = b'{"nodes": [], "connections": []}' if relative == 'canvas.json' else b'\x00original user bytes\xff'
    path.write_bytes(blob)
    return blob


@pytest.mark.parametrize('relative', PAYLOADS)
@pytest.mark.parametrize('action', ['delete', 'restore'])
def test_missing_project_metadata_never_discards_unrecognized_bytes(trash_library, relative, action):
    store, client = trash_library
    neighbor = store.create_project('旁观项目')['id']
    neighbor_before = trash_snapshot(store.root / neighbor)
    if action == 'delete':
        project = 'metadata-missing'
    else:
        project = store.create_project('正在恢复的项目')['id']
        assert client.delete(f'/api/project-library/{project}').status_code == 200
    live = store.root / project
    trashed = store.project_trash_root / project
    expected = seed_recoverable_bytes(live, relative)
    if action == 'delete':
        response = client.delete(f'/api/project-library/{project}')
        assert ((live / relative).is_file() or (trashed / relative).is_file()), response.text
        assert response.status_code == 200, response.text
        assert response.json()['metadata_missing'] is True
        assert not live.exists()
        assert (trashed / relative).read_bytes() == expected
        assert client.get('/api/project-library/trash').json()['projects'][0]['id'] == project
        assert client.post(f'/api/project-library/trash/{project}/restore').status_code == 200
        assert (live / relative).read_bytes() == expected
        assert not (live / 'project.json').exists()
    else:
        original = trash_snapshot(trashed)
        response = client.post(f'/api/project-library/trash/{project}/restore')
        assert (live / relative).is_file(), response.text
        assert response.status_code == 409, response.text
        assert (live / relative).read_bytes() == expected
        assert trash_snapshot(trashed) == original
    assert trash_snapshot(store.root / neighbor) == neighbor_before


def test_metadata_backup_can_be_recovered_after_trash_restore(trash_library):
    store, client = trash_library
    project = store.create_project('完整可恢复项目')['id']
    live = store.root / project
    original = (live / 'project.json').read_bytes()
    (live / 'project.json').replace(live / 'project.json.bak')
    before = trash_snapshot(live)
    assert client.delete(f'/api/project-library/{project}').status_code == 200
    trashed = store.project_trash_root / project
    assert {name: data for name, data in trash_snapshot(trashed).items()
            if name != '.firefly-damaged-trash.json'} == before
    restored = client.post(f'/api/project-library/trash/{project}/restore')
    assert restored.status_code == 200, restored.text
    assert restored.json()['project']['metadata_missing'] is True
    assert restored.json()['project']['canvas_id'] == project
    assert trash_snapshot(live) == before
    recovered = client.post(f'/api/canvases/{project}/recovery/restore', json={
        'file': 'project.json', 'backup': 'project.json.bak',
    })
    assert recovered.status_code == 200, recovered.text
    assert json.loads((live / 'project.json').read_bytes()) == json.loads(original)


def create_trash_link(link, target):
    if sys.platform == 'win32':
        subprocess.run(['cmd.exe', '/d', '/c', 'mklink', '/J', str(link), str(target)],
                       check=True, capture_output=True)
    else:
        link.symlink_to(target, target_is_directory=True)


@pytest.mark.allow_child('cmd', reason='Create an NTFS redirect inside the temporary damaged project fixture when requested')
@pytest.mark.parametrize('with_redirect', [False, True])
def test_permanent_delete_of_confirmed_damaged_project(trash_library, tmp_path, with_redirect):
    store, client = trash_library
    project = store.create_project('待永久删除的项目')['id']
    neighbor = store.create_project('旁观项目')['id']
    neighbor_before = trash_snapshot(store.root / neighbor)
    live = store.root / project
    (live / 'project.json').rename(live / 'project.json.bak')
    assert client.delete(f'/api/project-library/{project}').status_code == 200
    trashed = store.project_trash_root / project
    assert client.get('/api/project-library/trash').json()['projects'][0]['metadata_missing'] is True
    outside = tmp_path / 'outside-purge'
    outside.mkdir()
    sentinel = outside / 'original.bin'
    sentinel.write_bytes(b'do not follow')
    link = trashed / 'nested-redirect'
    if with_redirect:
        create_trash_link(link, outside)
    try:
        response = client.delete(f'/api/project-library/trash/{project}')
        assert sentinel.read_bytes() == b'do not follow'
        assert set(outside.iterdir()) == {sentinel}
        assert trash_snapshot(store.root / neighbor) == neighbor_before
        assert response.status_code == 200, response.text
        assert response.json() == {'id': project, 'permanently_deleted': True}
        assert not trashed.exists()
        assert client.get('/api/project-library/trash').json()['projects'] == []
    finally:
        if sys.platform == 'win32' and link.exists():
            os.rmdir(link)
        elif link.is_symlink():
            link.unlink()


def test_permanent_delete_rejects_unconfirmed_damaged_directory(trash_library):
    store, client = trash_library
    project = 'no-damaged-trash-receipt'
    trashed = store.project_trash_root / project
    seed_recoverable_bytes(trashed, 'canvas.json')
    before = trash_snapshot(trashed)
    response = client.delete(f'/api/project-library/trash/{project}')
    assert response.status_code == 404, response.text
    assert trash_snapshot(trashed) == before


@pytest.mark.parametrize('position', ['live-delete', 'live-restore', 'trashed-source', 'trash-root'])
@pytest.mark.allow_child('cmd', reason='Create an NTFS redirect entirely inside the temporary trash fixture')
def test_trash_lifecycle_does_not_follow_directory_redirects(trash_library, tmp_path, position):
    store, client = trash_library
    outside = tmp_path / 'unrelated'
    outside.mkdir()
    sentinel = outside / 'original.bin'
    sentinel.write_bytes(b'do not follow')
    project = 'redirect-project'
    if position in ('live-restore', 'trash-root'):
        project = store.create_project('重解析点对照')['id']
    if position == 'live-restore':
        assert client.delete(f'/api/project-library/{project}').status_code == 200
    if position == 'trash-root':
        link = store.project_trash_root
    elif position == 'trashed-source':
        link = store.project_trash_root / project
    else:
        link = store.root / project
    link.parent.mkdir(parents=True, exist_ok=True)
    create_trash_link(link, outside)
    try:
        if position in ('live-delete', 'trash-root'):
            response = client.delete(f'/api/project-library/{project}')
        else:
            response = client.post(f'/api/project-library/trash/{project}/restore')
        assert sentinel.read_bytes() == b'do not follow'
        assert response.status_code == 409, response.text
        assert link.exists()
        assert set(outside.iterdir()) == {sentinel}
    finally:
        if sys.platform == 'win32' and link.exists():
            os.rmdir(link)
        elif link.is_symlink():
            link.unlink()


def test_failed_damaged_trash_move_leaves_exact_live_tree(trash_library, monkeypatch):
    store, client = trash_library
    project = 'damaged-move-error'
    live = store.root / project
    trashed = store.project_trash_root / project
    for name in PAYLOADS:
        seed_recoverable_bytes(live, name)
    before = trash_snapshot(live)
    real_replace = os.replace

    def reject_one_move(source, destination):
        if Path(source) == live and Path(destination) == trashed:
            raise OSError('synthetic directory move refusal')
        return real_replace(source, destination)

    monkeypatch.setattr(os, 'replace', reject_one_move)
    response = client.delete(f'/api/project-library/{project}')
    assert trash_snapshot(live) == before, response.text
    assert response.status_code == 409, response.text
    assert not trashed.exists()


def test_log_shaped_bytes_without_trash_receipt_are_not_host_residue(trash_library):
    store, client = trash_library
    project = 'unowned-event-log'
    relative = 'agent-events/export.jsonl'
    live = store.root / project
    (live / relative).parent.mkdir(parents=True)
    data = b'{"seq":1}\n'
    (live / relative).write_bytes(data)
    response = client.delete(f'/api/project-library/{project}')
    assert response.status_code == 200, response.text
    assert (store.project_trash_root / project / relative).read_bytes() == data


def test_public_host_leftover_is_still_reaped_on_restore_and_delete(trash_library):
    store, client = trash_library
    project = store.create_project('宿主残留对照')['id']
    live = store.root / project
    route = f'/api/project-library/{project}'
    assert client.delete(route).status_code == 200
    log = live / 'agent-events' / 'agent-1.jsonl'
    log.parent.mkdir(parents=True)
    log.write_text('{"seq":1}\n', encoding='utf-8')
    assert client.delete(route).status_code == 404
    assert not live.exists()
    log.parent.mkdir(parents=True)
    log.write_text('{"seq":1}\n', encoding='utf-8')
    restored = client.post(f'/api/project-library/trash/{project}/restore')
    assert restored.status_code == 200, restored.text
    assert (live / 'project.json').is_file()
    assert not log.exists()
