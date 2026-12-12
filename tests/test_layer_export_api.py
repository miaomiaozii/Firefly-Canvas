"""Project-scoped, read-only PSD downloads (#718)."""
import asyncio
import io
import struct
import sys
import threading
import zlib
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image, PngImagePlugin
from psd_tools import PSDImage

import main
from firefly_projects import ORIGINAL_MEDIA_TRANSACTION_NAME, ProjectStore


ORIGIN = 'http://127.0.0.1:3161'
SAME_ORIGIN = {'Origin': ORIGIN}


@pytest.fixture(name='project')
def layer_export_project(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path / 'projects', snapshot_delay=0)
    monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', store)
    pid = store.create_project('图层导出')['id']
    client = TestClient(main.app, base_url=ORIGIN)
    try:
        yield store, pid, client
    finally:
        client.close()
        store.close()


def url(pid):
    return f'/api/project-library/{pid}/layer-exports/psd'


def body(*layers, filename='风景.psd'):
    return {'group_node_id': 'group', 'layers': list(layers), 'filename': filename}


def _layer_png(image, **options):
    stream = io.BytesIO()
    image.save(stream, 'PNG', **options)
    return stream.getvalue()


def layer(store, pid, name='图层', image=None, **options):
    pixels = image if image is not None else Image.new('RGBA', (2, 2), (11, 22, 33, 150))
    record = store.import_media(pid, _layer_png(pixels, **options), 'source.png', 'image/png')
    return {'asset_id': record['asset_id'], 'name': name}


def test_psd_attachment_preserves_request_order_visual_dimensions_and_project(project):
    store, pid, client = project
    raw = Image.new('RGB', (4, 6), 'red')
    raw.putpixel((0, 0), (20, 40, 80))
    orientation = Image.Exif()
    orientation[274] = 6
    bottom = layer(store, pid, '底图', raw, exif=orientation)
    small = layer(store, pid, '重名')
    large = Image.new('RGBA', (8, 6), (20, 90, 65, 200))
    large.putpixel((1, 1), (8, 12, 24, 160))
    top = layer(store, pid, '重名', large)
    store.apply_mutations(pid, [{'op': 'upsert_node', 'node': {
        'id': 'group', 'type': 'smart-group', 'images': [small, bottom],
    }}], base_revision=0)
    store.flush(pid)
    canvas, media = store.canvas(pid), store.list_media(pid)
    payload = body(bottom, small, top, filename='山水 /夜景 #1.psd')
    response = client.post(url(pid), json=payload, headers=SAME_ORIGIN)
    assert response.status_code == 200, response.text
    assert response.headers['content-type'] == 'image/vnd.adobe.photoshop'
    disposition = response.headers['content-disposition']
    assert disposition == 'attachment; filename="layers.psd"; filename*=UTF-8\'\'' + quote('山水 _夜景 #1.psd')
    assert response.headers['x-content-type-options'] == 'nosniff'
    assert response.headers['cache-control'] == 'private, no-store'
    psd = PSDImage.open(io.BytesIO(response.content))
    assert psd.size == (6, 4)
    assert [item.name for item in psd] == ['底图', '重名', '重名']
    assert psd[0].topil().convert('RGB').tobytes() == raw.transpose(Image.Transpose.ROTATE_270).tobytes()
    assert psd[1].bbox == (2, 1, 4, 3)
    assert psd[1].topil().getpixel((0, 0)) == (11, 22, 33, 150)
    assert psd[2].bbox == (0, 0, 6, 4)
    assert psd[2].topil().tobytes() == large.crop((1, 1, 7, 5)).tobytes()
    assert store.canvas(pid)['revision'] == canvas['revision']
    assert store.canvas(pid) == canvas
    assert store.list_media(pid) == media


@pytest.mark.parametrize('headers', [{}, {'Origin': 'http://localhost:3161'}, {'Origin': 'null'}])
def test_export_requires_same_origin(project, headers):
    store, pid, client = project
    assert client.post(url(pid), json=body(layer(store, pid)), headers=headers).status_code == 403


def test_missing_psd_dependency_explains_png_fallback(project, monkeypatch):
    store, pid, client = project
    monkeypatch.setitem(sys.modules, 'app.services.layer_export', None)
    response = client.post(url(pid), json=body(layer(store, pid)), headers=SAME_ORIGIN)
    assert response.status_code == 503
    assert 'psd-tools' in response.json()['detail']
    assert 'PNG 图层包' in response.json()['detail']


def test_only_image_media_in_the_selected_project_can_be_exported(project):
    store, pid, client = project
    local = layer(store, pid)
    other = store.create_project('Other')['id']
    foreign = layer(store, other, image=Image.new('RGB', (5, 1), 'blue'))
    video = store.import_media(pid, struct.pack('>I4s4sI', 16, b'ftyp', b'isom', 0), 'clip.mp4')
    damaged = store.import_media(pid, b'\x89PNG\r\n\x1a\ninvalid', 'damaged.png')
    assert video['kind'] == 'video' and damaged['kind'] == 'image'
    before = store.list_media(pid)
    assert client.post(url(pid), json=body(local, foreign), headers=SAME_ORIGIN).status_code == 404
    for record in (video, damaged):
        invalid = {'asset_id': record['asset_id'], 'name': '不可用'}
        assert client.post(url(pid), json=body(local, invalid), headers=SAME_ORIGIN).status_code == 415
    assert store.list_media(pid) == before
    assert client.post(url(pid), json=body(local), headers=SAME_ORIGIN).status_code == 200


def test_pending_original_media_transaction_is_not_replayed(project):
    store, pid, client = project
    entry = layer(store, pid)
    transaction = store.root / pid / 'trash' / ORIGINAL_MEDIA_TRANSACTION_NAME
    transaction.parent.mkdir(exist_ok=True)
    transaction.write_bytes(b'pending')
    response = client.post(url(pid), json=body(entry), headers=SAME_ORIGIN)
    assert response.status_code == 409
    assert transaction.read_bytes() == b'pending'


def test_layer_count_limits_include_repeated_assets(project):
    store, pid, client = project
    entry = layer(store, pid)
    for count, status in [(0, 422), (33, 413), (32, 200)]:
        response = client.post(url(pid), json=body(*([entry] * count)), headers=SAME_ORIGIN)
        assert response.status_code == status, response.text
    assert len(PSDImage.open(io.BytesIO(response.content))) == 32


def test_total_pixels_are_checked_from_headers_before_decoding_any_layer(project, monkeypatch):
    store, pid, client = project
    first = layer(store, pid)
    # A 4096² IHDR without that pixel buffer keeps the limit test small and independent of encoder performance.
    data = bytearray(_layer_png(Image.new('RGBA', (1, 1))))
    struct.pack_into('>II', data, 16, 4096, 4096)
    struct.pack_into('>I', data, 29, zlib.crc32(data[12:29]))
    asset = store.import_media(pid, bytes(data), 'large.png')
    large = {'asset_id': asset['asset_id'], 'name': '大图'}

    def forbidden(*args, **kwargs):
        pytest.fail('decoding started before the total pixel budget was checked')

    monkeypatch.setattr(PngImagePlugin.PngImageFile, 'load', forbidden)
    response = client.post(url(pid), json=body(first, *([large] * 6)), headers=SAME_ORIGIN)
    assert response.status_code == 413, response.text


def test_oversize_psd_canvas_is_not_silently_saved_as_psb(project):
    store, pid, client = project
    wide = layer(store, pid, image=Image.new('RGB', (30001, 1)))
    assert client.post(url(pid), json=body(wide), headers=SAME_ORIGIN).status_code == 413


@pytest.mark.parametrize('cancel', [False, True])
def test_process_wide_busy_response_until_worker_finishes(project, monkeypatch, cancel):
    from app.services import layer_export

    store, pid, client = project
    other = store.create_project('Other')['id']
    payload = body(layer(store, pid))
    other_payload = body(layer(store, other))
    build = layer_export.build_layered_psd
    release = threading.Event()

    async def overlap(patch):
        loop = asyncio.get_running_loop()
        # A queued second export would succeed after the first, instead of immediately reporting 409.
        loop.set_default_executor(ThreadPoolExecutor(max_workers=1))
        started = asyncio.Event()
        event_thread = threading.get_ident()

        def blocked(*args, **kwargs):
            assert threading.get_ident() != event_thread
            loop.call_soon_threadsafe(started.set)
            assert release.wait(10)
            return build(*args, **kwargs)

        patch.setattr(layer_export, 'build_layered_psd', blocked)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url=ORIGIN,
                                     headers=SAME_ORIGIN) as http:
            first = asyncio.create_task(http.post(url(pid), json=payload))
            first.add_done_callback(lambda _: started.set())
            try:
                await asyncio.wait_for(started.wait(), 5)
                assert not first.done(), first.result().status_code
                if cancel:
                    first.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await first
                second = await asyncio.wait_for(http.post(url(other), json=other_payload), 3)
                assert second.status_code == 409, second.text
            finally:
                release.set()
            if not cancel:
                assert (await first).status_code == 200

    with monkeypatch.context() as patch:
        asyncio.run(overlap(patch))
    assert client.post(url(other), json=other_payload, headers=SAME_ORIGIN).status_code == 200
