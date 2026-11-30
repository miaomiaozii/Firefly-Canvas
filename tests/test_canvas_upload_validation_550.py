"""#550: multipart canvas uploads validate bytes without changing other callers."""
from base64 import b64decode
from io import BytesIO
from pathlib import Path
import warnings
import wave

from fastapi.testclient import TestClient
from PIL import Image
import pytest
from starlette.datastructures import UploadFile

import main
from app.core import validate_generated_image

UPLOAD = '/api/ai/upload'
MAX_BYTES = 50 * 1024 * 1024
# A single VP9 frame in a WebM container; no external decoder is needed to run the test.
WEBM = b64decode(
    'GkXfo59ChoEBQveBAULygQRC84EIQoKEd2VibUKHgQJChYECGFOAZwH/////////EU2bdKtNu4tTq4QVSalmU6yBoU27i1OrhBZUrmtTrIHLTbuMU6uEElTDZ1OsggEY7AEAAAAAAABoAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAVSalmpSrXsYMPQkBNgIxMYXZmNjMuMS4xMDFXQYxMYXZmNjMuMS4xMDEWVK5ryK4BAAAAAAAAP9eBAXPFiOVET7u7L9N1nIEAIrWcg3VuZIiBAIaFVl9WUDmDgQEj44OEO5rKAOCQsIEQuoEQmoECVbCEVbmBARJUw2fac3OfY8CAZ8iZRaOHRU5DT0RFUkSHjExhdmY2My4xLjEwMXNztWPAi2PFiOVET7u7L9N1Z8ikRaOHRU5DT0RFUkSHl0xhdmM2My4xLjEwMSBsaWJ2cHgtdnA5H0O2dbDngQCjq4EAAICCSYNCAADwAPYAOCQcGEoAADBgAAAYf//+CFj/////kKB///9f8AA='
)


@pytest.fixture
def upload_client(monkeypatch, tmp_path):
    input_dir = tmp_path / 'input'
    input_dir.mkdir()
    monkeypatch.setattr(main, 'OUTPUT_INPUT_DIR', str(input_dir))
    client = TestClient(main.app, base_url='http://127.0.0.1')
    try:
        yield client, input_dir
    finally:
        client.close()


def canvas_upload_image_bytes(fmt, **options):
    out = BytesIO()
    Image.new('RGB', (8, 8), 'red').save(out, fmt, **options)
    return out.getvalue()


def wav_bytes():
    out = BytesIO()
    with wave.open(out, 'wb') as handle:
        handle.setparams((1, 2, 8000, 0, 'NONE', 'not compressed'))
        handle.writeframes(bytes(16))
    return out.getvalue()


def post_canvas(client, items):
    return client.post(UPLOAD, data={'canvas_media': 'true'}, files=[('files', item) for item in items])


def assert_files_on_disk(input_dir, uploaded, expected_payloads):
    saved = {Path(file['url']).name: payload for file, payload in zip(uploaded, expected_payloads, strict=True)}
    assert {path.name: path.read_bytes() for path in input_dir.iterdir()} == saved


def test_mixed_canvas_batch_accepts_valid_siblings_and_writes_no_rejected_bytes(upload_client):
    client, input_dir = upload_client
    png, jpeg = canvas_upload_image_bytes('PNG'), canvas_upload_image_bytes('JPEG')
    gif = canvas_upload_image_bytes('GIF', save_all=True, append_images=[Image.new('RGB', (8, 8), 'blue')])
    with Image.open(BytesIO(gif[:-9])) as first_frame:
        first_frame.load()
    items = [
        ('扫描.tiff', canvas_upload_image_bytes('TIFF'), 'image/tiff'),
        ('mislabeled.jpg', png, 'video/webm'),
        ('truncated.png', png[:len(png) // 2], 'image/png'),
        ('garbage.png', b'not an image', 'application/octet-stream'),
        ('zero.png', b'', 'image/png'),
        ('readme.txt', b'hello', 'text/plain'),
        ('disguised.mp4', b'not a video', 'video/mp4'),
        ('mislabeled.png', jpeg, 'image/png'),
        ('late-frame.gif', gif[:-9], 'image/gif'),
        ('next-gen.avif', canvas_upload_image_bytes('AVIF'), 'image/avif'),
        ('art.svg', b'<svg xmlns="http://www.w3.org/2000/svg"/>', 'image/svg+xml'),
        ('missing-checksum.png', png[:-1], 'image/png'),
        ('missing-trailer.gif', gif[:-1], 'image/gif'),
        ('header-only.wav', wav_bytes()[:12], 'audio/wav'),
    ]

    response = post_canvas(client, items)
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {'files', 'errors'}
    assert [(f['name'], f['kind'], f['mime'], Path(f['url']).suffix) for f in body['files']] == [
        ('mislabeled.jpg', 'image', 'image/png', '.png'),
        ('mislabeled.png', 'image', 'image/jpeg', '.jpg'),
    ]
    assert [(err['index'], err['name'], err['code']) for err in body['errors']] == [
        (0, '扫描.tiff', 'unsupported'),
        (2, 'truncated.png', 'invalid'),
        (3, 'garbage.png', 'invalid'),
        (4, 'zero.png', 'empty'),
        (5, 'readme.txt', 'unsupported'),
        (6, 'disguised.mp4', 'invalid'),
        (8, 'late-frame.gif', 'invalid'),
        (9, 'next-gen.avif', 'unsupported'),
        (10, 'art.svg', 'unsupported'),
        (11, 'missing-checksum.png', 'invalid'),
        (12, 'missing-trailer.gif', 'invalid'),
        (13, 'header-only.wav', 'invalid'),
    ]
    for err in body['errors']:
        assert set(err) == {'index', 'name', 'code', 'message'}
        assert err['message'] and '在线模型' not in err['message']
        if err['code'] == 'unsupported':
            assert all(fmt in err['message'] for fmt in ('PNG', 'JPEG', 'WebP', 'GIF'))
    assert_files_on_disk(input_dir, body['files'], [png, jpeg])


def test_canvas_keeps_webp_animation_and_existing_audio_video_uploads(upload_client):
    client, input_dir = upload_client
    animation_options = dict(save_all=True, append_images=[Image.new('RGB', (8, 8), 'blue')], duration=100)
    webp, gif, wav = canvas_upload_image_bytes('WEBP', **animation_options), canvas_upload_image_bytes('GIF', **animation_options), wav_bytes()
    response = post_canvas(client, [
        ('picture.bin', webp, 'application/octet-stream'),
        ('animation.gif', gif, 'image/gif'),
        ('voice.wav', wav, 'audio/wav'),
        ('clip.webm', WEBM, 'video/webm'),
    ])
    assert response.status_code == 200, response.text
    body = response.json()
    assert body['errors'] == []
    assert [(f['name'], f['kind'], f['mime'], Path(f['url']).suffix) for f in body['files']] == [
        ('picture.bin', 'image', 'image/webp', '.webp'),
        ('animation.gif', 'image', 'image/gif', '.gif'),
        ('voice.wav', 'audio', 'audio/wav', '.wav'),
        ('clip.webm', 'video', 'video/webm', '.webm'),
    ]
    assert_files_on_disk(input_dir, body['files'], [webp, gif, wav, WEBM])


def test_canvas_upload_accepts_archive_supported_metadata_and_dimensions(upload_client):
    client, input_dir = upload_client
    large = BytesIO()
    Image.new('1', (10000, 10000), 0).save(large, 'PNG')
    png, gif = canvas_upload_image_bytes('PNG'), canvas_upload_image_bytes('GIF')
    items = [
        ('padded.png', png + b'\0\ntrailing metadata', 'image/png'),
        ('padded.gif', gif + b'\0', 'image/gif'),
        ('large.png', large.getvalue(), 'image/png'),
    ]
    with warnings.catch_warnings():
        warnings.simplefilter('ignore', Image.DecompressionBombWarning)
        assert [validate_generated_image(BytesIO(data))[2] for _, data, _ in items] == [mime for _, _, mime in items]
        response = post_canvas(client, items)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body['errors'] == []
    assert [(file['name'], file['mime']) for file in body['files']] == [(name, mime) for name, _, mime in items]
    assert_files_on_disk(input_dir, body['files'], [data for _, data, _ in items])


def test_canvas_upload_recognizes_non_image_mp4_boxes_without_brand_allowlist(upload_client):
    client, input_dir = upload_client

    def box(tag, data):
        return (8 + len(data)).to_bytes(4, 'big') + tag + data

    def ftyp(brand):
        return box(b'ftyp', brand + bytes(4) + brand)

    separate_boxes = box(b'moov', b'') + box(b'mdat', b'fixture data')
    candidates = [
        (f'video-{index}.mp4', ftyp(brand) + separate_boxes, 'video/mp4')
        for index, brand in enumerate((b'XAVC', b'MP4 ', b'mmp4', b'NDSC', b'CAEP', b'M4VP', b'f4v ', b'avc3', b'hvc1'))
    ]
    not_movies = [
        ('image.mp4', ftyp(b'avif') + separate_boxes, 'video/mp4'),
        ('not-boxes.mp4', ftyp(b'isom') + box(b'mdat', b'moov is not a box here'), 'video/mp4'),
        ('truncated-box.mp4', (ftyp(b'isom') + separate_boxes)[:-1], 'video/mp4'),
    ]
    response = post_canvas(client, candidates + not_movies)
    assert response.status_code == 200, response.text
    body = response.json()
    assert [file['name'] for file in body['files']] == [name for name, _, _ in candidates]
    assert [err['name'] for err in body['errors']] == [name for name, _, _ in not_movies]
    assert_files_on_disk(input_dir, body['files'], [data for _, data, _ in candidates])


def test_canvas_oversize_read_is_bounded_and_later_sibling_survives(upload_client, monkeypatch):
    client, input_dir = upload_client
    read_sizes = []
    original_read = UploadFile.read

    async def record_size(self, size=-1):
        read_sizes.append(size)
        return await original_read(self, size)

    monkeypatch.setattr(UploadFile, 'read', record_size)
    jpg = canvas_upload_image_bytes('JPEG')
    response = post_canvas(client, [
        ('oversize.png', bytes(MAX_BYTES + 1), 'image/png'),
        ('valid.jpeg', jpg, 'image/jpeg'),
    ])
    assert response.status_code == 200, response.text
    body = response.json()
    assert [(err['index'], err['name'], err['code']) for err in body['errors']] == [(0, 'oversize.png', 'oversize')]
    assert read_sizes and all(0 < size <= MAX_BYTES + 1 for size in read_sizes)
    assert_files_on_disk(input_dir, body['files'], [jpg])


@pytest.mark.parametrize('form', [{}, {'canvas_media': 'false'}])
def test_legacy_upload_keeps_original_shape_and_opaque_attachments(upload_client, form):
    client, input_dir = upload_client
    doc = b'legacy attachment'
    invalid = b'legacy image declared in metadata'
    response = client.post(UPLOAD, data=form, files=[
        ('files', ('notes.txt', doc, 'text/plain')),
        ('files', ('broken.tiff', invalid, 'image/tiff')),
        ('files', ('empty.png', b'', 'image/png')),
    ])
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {'files'}
    assert [(f['name'], f['kind'], f['mime'], Path(f['url']).suffix) for f in body['files']] == [
        ('notes.txt', 'file', 'text/plain', '.txt'),
        ('broken.tiff', 'image', 'image/tiff', '.png'),
    ]
    assert_files_on_disk(input_dir, body['files'], [doc, invalid])
