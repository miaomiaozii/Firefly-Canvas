import ctypes
from contextlib import closing, contextmanager
from ctypes import wintypes
import json
import sys

import pytest
from fastapi.testclient import TestClient

import main
from firefly_projects import ProjectStore, ProjectStoreError


@contextmanager
def exclusive_document(path):
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    create.restype = wintypes.HANDLE
    close = kernel.CloseHandle
    close.argtypes = (wintypes.HANDLE,)
    handle = create(str(path), 0x80000000, 0, None, 3, 0x80, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield
    finally:
        assert close(handle)


@pytest.fixture
def document_project(tmp_path, monkeypatch):
    root = tmp_path / 'projects'
    user_store = ProjectStore(root, snapshot_delay=3600)
    project = user_store.create_project('isolated document test')['id']
    user_store.close()
    store = ProjectStore(root, snapshot_delay=3600)
    monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', store)
    with TestClient(main.app, base_url='http://127.0.0.1',
                    headers={'Origin': 'http://127.0.0.1'}) as client:
        yield store, client, project, root / project
    store.close()


@pytest.mark.skipif(sys.platform != 'win32', reason='requires Windows sharing semantics')
def test_locked_history_does_not_block_canvas_save_or_replace_records(document_project):
    store, client, project, directory = document_project
    endpoint = f'/api/project-library/{project}'
    history = directory / 'history.json'
    records = [{'id': f'entry-{i}', 'prompt': f'entry {i}'} for i in range(20)]
    store.apply_mutations(project, [{'op': 'set_canvas_meta', 'history': records}], base_revision=0)
    store.flush(project)
    before = history.read_bytes()
    with exclusive_document(history):
        with pytest.raises(PermissionError):
            history.read_bytes()
        opened = client.get(endpoint)
        assert opened.status_code == 200, opened.text
        assert opened.json()['canvas'].get('history_unavailable') is True
        assert [row['id'] for row in store._histories[project]] == [row['id'] for row in records]
        denied = client.patch(f'{endpoint}/canvas', json={
            'base_revision': opened.json()['canvas']['revision'],
            'mutations': [{'op': 'set_canvas_meta', 'history': []}],
        })
        assert denied.status_code == 503, denied.text
        assert denied.json()['code'] == 'project_document_unavailable'
        removed = client.post(f'{endpoint}/history/delete', json={
            'base_revision': opened.json()['canvas']['revision'], 'history_id': records[0]['id'],
        })
        assert removed.status_code == 503, removed.text
        assert client.get(f'{endpoint}/export').status_code == 503
        patched = client.patch(f'{endpoint}/canvas', json={
            'base_revision': opened.json()['canvas']['revision'],
            'mutations': [{'op': 'upsert_node', 'node': {'id': 'new', 'type': 'prompt', 'text': 'saved'}}],
        })
        assert patched.status_code == 200, patched.text
        flushed = client.post(f'{endpoint}/flush')
        assert flushed.status_code == 200, flushed.text
        assert flushed.json()['history_unavailable'] is True
        assert json.loads((directory / 'canvas.json').read_bytes())['nodes'][0]['text'] == 'saved'
    assert history.read_bytes() == before
    reopened = client.get(endpoint).json()['canvas']
    assert not reopened.get('history_unavailable')
    assert [row['id'] for row in reopened['history']] == [row['id'] for row in records]


@pytest.mark.skipif(sys.platform != 'win32', reason='requires Windows sharing semantics')
def test_locked_index_reports_unavailable_without_importing(document_project):
    store, client, project, directory = document_project
    existing = store.import_media(project, b'first media', 'first.txt', 'text/plain')
    index = directory / 'media' / 'index.json'
    before = index.read_bytes()
    paths = set(index.parent.iterdir())
    with exclusive_document(index):
        with pytest.raises(ProjectStoreError, match='暂不可用'):
            store.import_media(project, b'second media', 'second.txt', 'text/plain')
        endpoint = f'/api/project-library/{project}'
        assert client.get(f'{endpoint}/media').status_code == 503
        assert client.get(f'{endpoint}/export').status_code == 503
        assert set(index.parent.iterdir()) == paths
    assert index.read_bytes() == before
    assert store.media_record(project, existing['asset_id'])['asset_id'] == existing['asset_id']


@pytest.mark.skipif(sys.platform != 'win32', reason='requires Windows sharing semantics')
def test_locked_canvas_does_not_restore_readable_backup(document_project):
    _, _, project, directory = document_project
    primary = directory / 'canvas.json'
    before = primary.read_bytes()
    (directory / 'canvas.json.bak').write_bytes(before)
    with closing(ProjectStore(directory.parent, snapshot_delay=3600)) as reopened:
        with exclusive_document(primary):
            with pytest.raises(ProjectStoreError, match='canvas.json 暂不可用'):
                reopened.open_project(project)
        assert project not in reopened._canvases
        assert primary.read_bytes() == before
        assert not list(directory.glob('canvas.json.corrupt-*'))
        assert reopened.open_project(project)['canvas']['id'] == project


@pytest.mark.skipif(sys.platform != 'win32', reason='requires Windows sharing semantics')
def test_locked_history_leaves_cold_cache_and_legacy_inline_records_intact(document_project):
    _, _, project, directory = document_project
    history = directory / 'history.json'
    canvas_file = directory / 'canvas.json'
    inline = [{'id': 'legacy', 'prompt': 'old project record'}]
    canvas = json.loads(canvas_file.read_bytes())
    canvas['logs'] = inline
    canvas_file.write_text(json.dumps(canvas), encoding='utf-8')
    before = history.read_bytes()
    with closing(ProjectStore(directory.parent, snapshot_delay=3600)) as reopened:
        with exclusive_document(history):
            view = reopened.open_project(project)['canvas']
            assert view['history_unavailable'] is True
            assert 'logs' not in view and project not in reopened._histories
            reopened.apply_mutations(project, [{'op': 'upsert_node',
                'node': {'id': 'edited', 'type': 'prompt', 'text': 'saved'}}],
                base_revision=view['revision'])
            assert reopened.flush(project)['history_unavailable'] is True
            assert json.loads(canvas_file.read_bytes())['logs'] == inline
        assert history.read_bytes() == before
        assert reopened.open_project(project)['canvas']['history'] == inline
        reopened.flush(project)
        assert json.loads(history.read_bytes())['records'] == inline
        assert 'logs' not in json.loads(canvas_file.read_bytes())


def test_auxiliary_restore_uses_selected_backup_and_preserves_primary(document_project):
    store, client, project, directory = document_project
    project_url = f'/api/project-library/{project}'
    recovery_url = f'/api/canvases/{project}/recovery'
    for index in range(2):
        revision = store.canvas(project)['revision']
        store.apply_mutations(project, [{'op': 'set_canvas_meta', 'history': [{'id': str(index)}]}],
                              base_revision=revision)
        store.flush(project)
    first_media = store.import_media(project, b'first', 'first.bin')['asset_id']
    store.import_media(project, b'second', 'second.bin')
    entries = {item['file']: item for item in client.get(f'{recovery_url}/backups').json()['backups']}
    for relative in ('history.json', 'media/index.json'):
        slot = relative + '.bak'
        assert entries[slot]['valid'] is True
        path = directory / relative
        before = path.read_bytes()
        response = client.post(f'{recovery_url}/restore', json={'file': relative, 'backup': slot})
        assert response.status_code == 200, response.text
        restored = response.json()['restored']
        assert restored['restored_from'] == slot
        assert path.with_name(restored['quarantined']).read_bytes() == before
        assert json.loads(path.read_bytes()) == json.loads((directory / slot).read_bytes())
    assert [row['id'] for row in client.get(project_url).json()['canvas']['history']] == ['0']
    assert [row['asset_id'] for row in store.list_media(project)] == [first_media]


def test_export_refuses_all_missing_media_ids_before_creating_archive(document_project):
    store, client, project, directory = document_project
    assets = [store.import_media(project, data, 'source.png', 'image/png')['asset_id']
              for data in (b'synthetic first source', b'synthetic second source')]
    store.apply_mutations(project, [{'op': 'upsert_node', 'node': {
        'id': f'media-{i}', 'type': 'smart-image', 'images': [{'asset_id': asset}],
    }} for i, asset in enumerate(assets)], base_revision=0)
    store.flush(project)
    index = directory / 'media' / 'index.json'
    index.write_text('{"items": {}}', encoding='utf-8')
    baseline = index.read_bytes()
    response = client.get(f'/api/project-library/{project}/export')
    assert response.status_code == 400, response.text
    assert all(asset in response.json()['detail'] for asset in assets)
    assert index.read_bytes() == baseline


@pytest.mark.parametrize('relative,key,expected', [('history.json', 'records', []),
                                                    ('media/index.json', 'items', {})])
@pytest.mark.parametrize('state', ['missing', 'corrupt'])
def test_document_defaults_only_after_missing_or_quarantine(document_project, relative, key, expected, state):
    store, _, project, directory = document_project
    path = directory / relative
    path.unlink(missing_ok=True)
    raw = b'{"broken":'
    if state == 'corrupt':
        path.write_bytes(raw)
    result = store._load_history(project) if key == 'records' else store._load_media_index(project)[key]
    assert result == expected
    copies = list(path.parent.glob(path.name + '.corrupt-*'))
    if state == 'corrupt':
        assert len(copies) == 1 and copies[0].read_bytes() == raw
    else:
        assert not copies
    assert not path.exists()
