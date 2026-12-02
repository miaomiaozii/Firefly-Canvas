import ctypes
import json
import sys
from contextlib import contextmanager
from ctypes import wintypes

import pytest

from firefly_json_io import quarantine_corrupt_json
from firefly_projects import CleanupDrift, ProjectDocumentUnavailable, ProjectStore, ProjectStoreError


@pytest.fixture
def cleanup_document_project(tmp_path):
    store = ProjectStore(tmp_path / 'projects', snapshot_delay=3600)
    project_id = store.create_project('cleanup documents')['id']
    try:
        yield store, project_id, store.root / project_id
    finally:
        store.close()


def _media(store, project_id, name, *, candidate=False):
    return store.import_media(
        project_id, name.encode(), name + '.png', 'image/png',
        source_info={'type': 'online_generation', 'lifecycle': 'transient'} if candidate else None,
    )


def _execute(store, project_id, preview):
    return store.execute_project_cleanup(
        project_id,
        revision=preview['revision'],
        ownership_proof=preview['ownership_proof'],
        candidate_asset_ids=[item['asset_id'] for item in preview['candidates']],
    )


def _cleanup_document_snapshot(directory):
    return {path.relative_to(directory): path.read_bytes() for path in directory.rglob('*') if path.is_file()}


@contextmanager
def _exclusive_document(path):
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    create.restype = wintypes.HANDLE
    close = kernel.CloseHandle
    close.argtypes = (wintypes.HANDLE,)
    close.restype = wintypes.BOOL
    handle = create(str(path), 0x80000000, 0, None, 3, 0x80, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield
    finally:
        assert close(handle)


def test_cleanup_catalog_recovery_changes_proof_without_pinning_media(cleanup_document_project):
    store, project_id, directory = cleanup_document_project
    candidate = _media(store, project_id, 'candidate', candidate=True)
    retired = _media(store, project_id, 'retired')
    assert store.delete_media_if_unreferenced(project_id, retired['asset_id'])
    _media(store, project_id, 'kept')

    media = directory / 'media'
    index = media / 'index.json'
    slots = [media / f'index.json{suffix}' for suffix in ('.bak', '.bak-2', '.bak-3')]
    assert all(candidate['asset_id'] in json.loads(path.read_bytes())['items'] for path in slots)
    assert retired['asset_id'] in json.loads(slots[1].read_bytes())['items']
    assert not (media / retired['filename']).exists()
    live_index = index.read_bytes()
    index.write_bytes(b'{damaged-index')
    quarantine = quarantine_corrupt_json(index)
    assert quarantine is not None
    index.write_bytes(live_index)

    before = _cleanup_document_snapshot(directory)
    preview = store.preview_project_cleanup(project_id)
    assert [item['asset_id'] for item in preview['candidates']] == [candidate['asset_id']]
    assert _cleanup_document_snapshot(directory) == before

    slots[0].write_bytes(slots[1].read_bytes())
    with pytest.raises(CleanupDrift, match='所有权证明'):
        _execute(store, project_id, preview)
    assert (media / candidate['filename']).is_file()

    preview = store.preview_project_cleanup(project_id)
    copies_before = {path: path.read_bytes() for path in (*slots, quarantine)}
    assert _execute(store, project_id, preview)['deleted_count'] == 1
    assert not (media / candidate['filename']).exists()
    assert all(path.read_bytes() == content for path, content in copies_before.items())
    assert store.preview_project_cleanup(project_id)['candidates'] == []


@pytest.mark.parametrize(('name', 'is_directory'), [
    ('index.json.bak-4', False),
    ('index.json.corrupt-handwritten', False),
    ('index.json.corrupt-20260101T010203Z-other', False),
    ('index.json.bak-2', True),
    ('index.json.corrupt-20260101T010203Z-1', True),
])
def test_cleanup_fails_closed_on_catalog_lookalikes_and_directories(cleanup_document_project, name, is_directory):
    store, project_id, directory = cleanup_document_project
    artifact = directory / 'media' / name
    if is_directory:
        artifact.mkdir()
    else:
        artifact.write_bytes(b'{"items": {}}')
    with pytest.raises(ProjectStoreError, match='媒体目录|未索引媒体'):
        store.preview_project_cleanup(project_id)


@pytest.mark.parametrize('suffix', ['.bak', '.bak-2', '.bak-3'])
def test_each_history_backup_is_an_owner_and_invalidates_confirmations(cleanup_document_project, suffix):
    store, project_id, directory = cleanup_document_project
    candidate = _media(store, project_id, 'candidate', candidate=True)
    preview = store.preview_project_cleanup(project_id)
    assert preview['candidate_count'] == 1

    backup = directory / f'history.json{suffix}'
    backup.write_text(json.dumps({'records': [{'outputs': [{'asset_id': candidate['asset_id']}]}]}))
    with pytest.raises(CleanupDrift, match='所有权证明'):
        _execute(store, project_id, preview)
    assert store.preview_project_cleanup(project_id)['candidates'] == []
    assert (directory / 'media' / candidate['filename']).is_file()


@pytest.mark.parametrize('raw', [b'{broken', b'{"records": {}}'])
def test_invalid_history_backup_blocks_cleanup_without_repair(cleanup_document_project, raw):
    store, project_id, directory = cleanup_document_project
    _media(store, project_id, 'candidate', candidate=True)
    (directory / 'history.json.bak-3').write_bytes(raw)
    before = _cleanup_document_snapshot(directory)
    with pytest.raises(ProjectStoreError, match='恢复数据'):
        store.preview_project_cleanup(project_id)
    assert _cleanup_document_snapshot(directory) == before


@pytest.mark.skipif(sys.platform != 'win32', reason='requires Windows sharing semantics')
def test_locked_history_backup_blocks_cleanup_without_repair(cleanup_document_project):
    store, project_id, directory = cleanup_document_project
    _media(store, project_id, 'candidate', candidate=True)
    backup = directory / 'history.json.bak-2'
    backup.write_bytes(b'{"records": []}')
    before = _cleanup_document_snapshot(directory)
    with _exclusive_document(backup):
        with pytest.raises(ProjectStoreError, match='恢复数据'):
            store.preview_project_cleanup(project_id)
    assert _cleanup_document_snapshot(directory) == before


@pytest.mark.skipif(sys.platform != 'win32', reason='requires Windows sharing semantics')
@pytest.mark.parametrize('sidecar', ['history.json', 'media/index.json'])
def test_locked_sidecar_blocks_direct_delete_archive_restore_before_changes(cleanup_document_project, sidecar):
    store, project_id, directory = cleanup_document_project
    live = _media(store, project_id, 'live')
    archived = _media(store, project_id, 'archived')
    expired = _media(store, project_id, 'expired')
    store.archive_unreferenced_media(project_id, archived['asset_id'])
    store.archive_unreferenced_media(project_id, expired['asset_id'])
    revision = store.open_project(project_id)['canvas']['revision']
    trash_path = directory / 'trash' / 'index.json'
    trash = json.loads(trash_path.read_bytes())
    next(item for item in trash['items'] if item['asset_id'] == expired['asset_id'])['expires_at'] = 1
    trash_path.write_text(json.dumps(trash), encoding='utf-8')
    before = _cleanup_document_snapshot(directory)

    with _exclusive_document(directory / sidecar):
        with pytest.raises(ProjectDocumentUnavailable, match='暂不可用'):
            store.delete_media_if_unreferenced(project_id, live['asset_id'])
        with pytest.raises(ProjectDocumentUnavailable, match='暂不可用'):
            store.archive_unreferenced_media(project_id, live['asset_id'])
        with pytest.raises(ProjectDocumentUnavailable, match='暂不可用'):
            store.restore_trash_media(project_id, archived['asset_id'], base_revision=revision)
    assert _cleanup_document_snapshot(directory) == before


def test_mutation_does_not_open_and_repair_damaged_history(cleanup_document_project):
    store, project_id, directory = cleanup_document_project
    live = _media(store, project_id, 'live')
    (directory / 'history.json').write_bytes(b'{bad-history')
    before = _cleanup_document_snapshot(directory)
    with pytest.raises(ProjectStoreError, match='history.json'):
        store.archive_unreferenced_media(project_id, live['asset_id'])
    assert _cleanup_document_snapshot(directory) == before
