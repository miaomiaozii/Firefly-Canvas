"""Harmless media fixtures for Store, .fly, previews, copying and Range (#564 A)."""
import io
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from firefly_projects import ProjectStore


@pytest.fixture
def media_policy_564(tmp_path, monkeypatch):
    import main

    store = ProjectStore(tmp_path / 'projects', snapshot_delay=0)
    uploads = tmp_path / 'uploads'
    monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', store)
    monkeypatch.setattr(main.app.state, 'project_media_copy_dependencies',
                        lambda: (main.project_store_call, uploads))
    client = TestClient(main.app, base_url='http://localhost', headers={'Origin': 'http://localhost'})
    yield store, client, uploads
    client.close()
    store.close()


def _image_bytes_564(format_name='PNG'):
    buffer = io.BytesIO()
    Image.new('RGB', (30, 20), 'purple').save(buffer, format=format_name)
    return buffer.getvalue()


def _assert_media_headers_564(response, mime, disposition):
    assert response.headers['content-type'] == mime
    assert response.headers['x-content-type-options'] == 'nosniff'
    assert response.headers['content-security-policy'] == "sandbox; default-src 'none'"
    assert response.headers['content-disposition'].split(';', 1)[0] == disposition


@pytest.mark.parametrize(('declared', 'name', 'known'), [
    ('text/html', 'note.html', True),
    ('image/svg+xml', 'drawing.svg', True),
    ('image/png', 'plain.png', False),
])
def test_direct_project_media_writes_content_type_564(media_policy_564, tmp_path, declared, name, known):
    store, _, _ = media_policy_564
    data = _image_bytes_564() if known else b'Ordinary plain fixture bytes.'
    mime = 'image/png' if known else 'application/octet-stream'
    source = tmp_path / name
    source.write_bytes(data)
    for method in ('bytes', 'file'):
        project_id = store.create_project(method)['id']
        record = (store.import_media(project_id, data, name, declared) if method == 'bytes'
                  else store.import_media_file(project_id, source, name, declared))
        assert record['mime_type'] == mime
        assert record['kind'] == ('image' if known else 'file')
        assert Path(store.media_record(project_id, record['asset_id'])['path']).read_bytes() == data


@pytest.mark.parametrize(('declared', 'name', 'known'), [
    ('text/html', 'note.html', True),
    ('image/svg+xml', 'drawing.svg', True),
    ('image/png', 'plain.png', False),
])
def test_legacy_and_fly_media_responses_follow_the_bytes_564(media_policy_564, tmp_path, declared, name, known):
    store, client, uploads = media_policy_564
    data = _image_bytes_564() if known else b'Ordinary plain fixture bytes.'
    mime = 'image/png' if known else 'application/octet-stream'
    project_id = store.create_project('old record')['id']
    record = store.import_media(project_id, data, name, declared)
    asset_id = record['asset_id']
    index_path = store.root / project_id / 'media' / 'index.json'
    index = json.loads(index_path.read_bytes())
    index['items'][asset_id].update(mime_type=declared, kind='image')
    legacy_index = json.dumps(index).encode('utf-8')
    index_path.write_bytes(legacy_index)

    package = tmp_path / 'sample.fly'
    store.export_fly_to(project_id, package)
    imported_id = store.import_fly(package)['id']
    assert store.media_record(imported_id, asset_id)['mime_type'] == mime

    for pid in (project_id, imported_id):
        url = f'/api/project-library/{pid}/media/{asset_id}'
        disposition = 'inline' if known else 'attachment'
        for request_url, params in ((url, None), ('/api/download-output', {'url': url, 'inline': '1'})):
            response = client.get(request_url, params=params)
            assert response.status_code == 200
            _assert_media_headers_564(response, mime, disposition)
            assert response.content == data
            partial = client.get(request_url, params=params, headers={'Range': 'bytes=10-16'})
            assert partial.status_code == 206
            _assert_media_headers_564(partial, mime, disposition)
            assert partial.headers['content-range'] == f'bytes 10-16/{len(data)}'
            assert partial.content == data[10:17]
        download = client.get('/api/download-output', params={'url': url})
        _assert_media_headers_564(download, mime, 'attachment')
        assert download.content == data
        preview = client.get(f'{url}/preview')
        copied = client.post(f'{url}/copy-to-global')
        if known:
            assert preview.status_code == copied.status_code == 200
            _assert_media_headers_564(preview, 'image/webp', 'inline')
            with Image.open(io.BytesIO(preview.content)) as image:
                assert image.size == (30, 20)
            assert all(path.suffix == '.png' and path.read_bytes() == data for path in uploads.iterdir())
        else:
            assert preview.status_code == copied.status_code == 400
    assert index_path.read_bytes() == legacy_index


def test_safe_media_static_mount_and_conditional_range_564(tmp_path):
    from fastapi import FastAPI
    from app.media_responses import MediaStaticFiles

    media_app = FastAPI()
    directory = tmp_path / 'media'
    directory.mkdir()
    body = _image_bytes_564()
    (directory / 'example.bin').write_bytes(body)
    (directory / 'plain.svg').write_bytes(b'Plain fixture text.')
    media_app.mount('/assets', MediaStaticFiles(directory=directory))
    with TestClient(media_app) as client:
        full = client.get('/assets/example.bin')
        _assert_media_headers_564(full, 'image/png', 'inline')
        assert full.content == body
        cached = client.get('/assets/example.bin', headers={'If-None-Match': full.headers['etag']})
        assert cached.status_code == 304
        assert cached.headers['x-content-type-options'] == 'nosniff'
        assert cached.headers['content-security-policy'] == "sandbox; default-src 'none'"
        partial = client.get('/assets/example.bin', headers={'Range': 'bytes=11-21', 'If-Range': full.headers['etag']})
        assert partial.status_code == 206 and partial.content == body[11:22]
        _assert_media_headers_564(partial, 'image/png', 'inline')
        plain = client.get('/assets/plain.svg')
        assert plain.content == b'Plain fixture text.'
        _assert_media_headers_564(plain, 'application/octet-stream', 'attachment')


def test_byte_whitelist_564():
    from app.media_types import sniff_media_type

    cases = {mime: _image_bytes_564(fmt) for mime, fmt in (
        ('image/png', 'PNG'), ('image/jpeg', 'JPEG'), ('image/webp', 'WEBP'), ('image/gif', 'GIF'))}
    cases.update({
        'video/mp4': b'\0\0\0\x18ftypisom\0\0\x02\0isommp42',
        'video/quicktime': b'\0\0\0\x14ftypqt  \0\0\0\0qt  ',
        'audio/mp4': b'\0\0\0\x14ftypM4A \0\0\0\0M4A ',
        'video/webm': b'\x1a\x45\xdf\xa3\x87\x42\x82\x84webm',
        'audio/wav': b'RIFF\x24\0\0\0WAVEfmt ',
        'audio/mpeg': b'\xff\xfb\x90\x64' + b'\0' * 413,
    })
    for mime, content in cases.items():
        assert sniff_media_type(content) == mime
    for content in (b'Ordinary text.', b'ID3', b'\x1a\x45\xdf\xa3\x8b\x42\x82\x88matroska',
                    b'\0\0\0\x14ftypavif\0\0\0\0avif'):
        assert sniff_media_type(content) == 'application/octet-stream'
