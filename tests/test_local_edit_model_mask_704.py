"""#704: local-edit model mask on Soon's Runware channel, offline transport only."""
import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import json
from os import stat_result
from pathlib import Path
import shutil
import time
from threading import Event
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image, ImageChops, ImageDraw

import main
from app.routers.api_ai import _MAX_UPLOAD_BYTES
from app.services import generation, soon_runware
from app.services.projects import is_persisted_local_edit_mask
from firefly_projects import LOCAL_EDIT_RECEIPTS_NAME, ProjectStore


_NB3 = 'runware/google-gemini-nano-banana-3'
_SUBMIT = 'https://api.soonstudio.ai/runware/v1'
_RESULT_URL = 'https://im.runware.ai/image/ws/704/result.png'
_PROMPT = 'Paint a small red cat inside the white mask'
_BASE_RGB = (20, 40, 60)
_MODEL_RGB = (200, 10, 10)
_BOX = (384, 384, 640, 640)
_STROKES = [{'w': 64, 'points': [[420, 420], [600, 600]]}]


def _png_704(image, fmt='PNG'):
    buffer = io.BytesIO()
    image.save(buffer, format=fmt)
    return buffer.getvalue()


def _data_url_704(raw, mime='image/png'):
    return f'data:{mime};base64,' + base64.b64encode(raw).decode('ascii')


def _decode_704(value):
    return Image.open(io.BytesIO(base64.b64decode(value.split(';base64,', 1)[1])))


def _mask(size=(1024, 1024), box=_BOX):
    mask = Image.new('L', size, 0)
    ImageDraw.Draw(mask).rectangle((box[0], box[1], box[2] - 1, box[3] - 1), fill=255)
    return mask


def _official_704(**changes):
    return {'id': 'soon-704', 'name': 'soon', 'base_url': 'https://api.soonstudio.ai', 'protocol': 'openai',
            'image_request_mode': 'openai', 'enabled': True, 'image_models': [_NB3], **changes}


class RunwareStub:
    """Fake Runware submit/poll; records every wire body and refuses any other host."""

    def __init__(self, monkeypatch, model_image=None):
        self.submits = []
        self.request_bodies = []
        self.checkpoints = []
        self.status = 202
        self.entered = Event()
        self.release = Event()
        self.release.set()
        self.model_png = _png_704(model_image or Image.new('RGB', (1024, 1024), _MODEL_RGB))
        monkeypatch.setattr(soon_runware, '_nb3_client', lambda *_: httpx.AsyncClient(
            transport=httpx.MockTransport(self.serve), trust_env=False))
        self.real_poll = soon_runware.runware_nb3_poll
        monkeypatch.setattr(soon_runware, 'runware_nb3_poll', self.poll)

    def serve(self, request):
        assert str(request.url) == _SUBMIT, request.url
        task = json.loads(request.content)[0]
        self.submits.append(task)
        self.request_bodies.append(request.content)
        self.entered.set()
        assert self.release.wait(20), 'test did not release Runware'
        if self.status != 202:
            return httpx.Response(self.status, json={'errors': [{'code': 'invalidApiKey', 'message': 'synthetic'}]})
        return httpx.Response(202, json={'data': [{'taskType': 'imageInference', 'taskUUID': task['taskUUID']}],
                                         'status': 'processing'})

    async def poll(self, _client, task_uuid, _headers, **_kwargs):
        return {'images': [{'url': _RESULT_URL}], 'request_id': task_uuid, 'cost': 0.047013}


def _run_adapter_704(stub, references, size='1024x1024'):
    async def checkpoint(task_uuid, *_args, **_kwargs):
        stub.checkpoints.append(task_uuid)

        async def retract():
            stub.checkpoints.append(('retract', task_uuid))
        return retract

    token = generation.IMAGE_POLL_RECEIPT.set(checkpoint)
    try:
        return asyncio.run(soon_runware.runware_nb3_generate(_PROMPT, size, _NB3, references, _official_704(), {}, None))
    finally:
        generation.IMAGE_POLL_RECEIPT.reset(token)


@pytest.fixture
def runware_704(monkeypatch):
    monkeypatch.setattr(main, 'api_headers', lambda **_kwargs: {'Authorization': 'Bearer synthetic-only-704'})
    return RunwareStub(monkeypatch)


def _base_ref(size=(1024, 1024)):
    return {'url': _data_url_704(_png_704(Image.new('RGB', size, _BASE_RGB))), 'kind': 'image', 'name': 'base.png'}


def _mask_ref(image, fmt='PNG'):
    mime = 'image/png' if fmt == 'PNG' else 'image/jpeg'
    return {'url': _data_url_704(_png_704(image, fmt), mime), 'kind': 'image', 'name': 'mask', 'role': 'mask'}


@pytest.mark.parametrize('base_size,mask_size,sent_size', [
    ((1024, 1024), (1024, 1024), (1024, 1024)),
    ((1024, 1024), (512, 512), (1024, 1024)),
    ((3000, 1500), (3000, 1500), (2048, 1024)),
])
def test_704_runware_sends_one_base_and_nearest_scaled_png_mask(runware_704, base_size, mask_size, sent_size):
    box = tuple(value * mask_size[0] // 1024 for value in _BOX) if mask_size[0] == mask_size[1] else (100, 100, 900, 700)
    _, result = _run_adapter_704(runware_704, [_base_ref(base_size), _mask_ref(_mask(mask_size, box))])

    [task] = runware_704.submits
    assert runware_704.checkpoints == [task['taskUUID']] and result['request_id'] == task['taskUUID']
    assert len(task['inputs']['referenceImages']) == 1
    assert task['inputs']['maskImage'].startswith('data:image/png;base64,')
    sent_base, sent_mask = _decode_704(task['inputs']['referenceImages'][0]), _decode_704(task['inputs']['maskImage'])
    assert sent_base.size == sent_mask.size == sent_size
    assert sent_mask.format == 'PNG' and set(sent_mask.convert('L').tobytes()) == {0, 255}


@pytest.mark.parametrize('case,message', [
    ('two-masks', '一张底图和一张蒙版'),
    ('mask-only', '一张底图和一张蒙版'),
    ('extra-reference', '一张底图和一张蒙版'),
    ('jpeg-mask', 'PNG'),
    ('black-mask', '白色'),
    ('small-base', '像素'),
])
def test_704_runware_rejects_invalid_mask_inputs_before_receipt(runware_704, case, message):
    references = {
        'two-masks': [_base_ref(), _mask_ref(_mask()), _mask_ref(_mask())],
        'mask-only': [_mask_ref(_mask())],
        'extra-reference': [_base_ref(), _base_ref(), _mask_ref(_mask())],
        'jpeg-mask': [_base_ref(), _mask_ref(_mask().convert('RGB'), 'JPEG')],
        'black-mask': [_base_ref(), _mask_ref(Image.new('L', (1024, 1024), 0))],
        'small-base': [_base_ref((800, 800)), _mask_ref(_mask((800, 800), (100, 100, 300, 300)))],
    }[case]
    with pytest.raises(HTTPException) as caught:
        _run_adapter_704(runware_704, references)

    assert caught.value.status_code == 400 and message in str(caught.value.detail), caught.value.detail
    assert runware_704.submits == [] and runware_704.checkpoints == []


def _refuse_transport(*_args, **_kwargs):
    raise AssertionError('a mask request must stop before any provider I/O')


def test_704_native_gemini_rejects_mask_instead_of_sending_it_as_reference(monkeypatch):
    monkeypatch.setattr(generation, '_create_image_transport_client', _refuse_transport)
    provider = {'id': 'gemini-704', 'name': 'Gemini 704', 'base_url': 'https://gemini-704.invalid',
                'protocol': 'gemini', 'enabled': True, 'image_models': ['gemini-3-pro-image-preview']}
    with pytest.raises(HTTPException) as caught:
        asyncio.run(generation.generate_gemini_provider_image(
            _PROMPT, '1024x1024', 'gemini-3-pro-image-preview', [_base_ref(), _mask_ref(_mask())], provider, {}))

    assert caught.value.status_code == 400 and 'Runware' in str(caught.value.detail), caught.value.detail


def test_704_soon_multipart_edit_rejects_mask_instead_of_uploading_it(monkeypatch):
    monkeypatch.setattr(generation, '_create_image_transport_client', _refuse_transport)
    model = 'gemini-3.1-flash-image-preview'
    provider = {'id': 'soon-edit-704', 'name': 'soon', 'base_url': 'https://api.soonstudio.ai/v1',
                'protocol': 'openai', 'image_request_mode': 'openai', 'enabled': True, 'image_models': [model]}
    assert generation._soon_reference_edit_provider(provider, model) is not provider
    with pytest.raises(HTTPException) as caught:
        asyncio.run(generation._generate_ai_image_impl(
            _PROMPT, '1024x1024', 'auto', model, [_base_ref(), _mask_ref(_mask())],
            preserve_model=True, approved_provider=provider))

    assert caught.value.status_code == 400 and 'Runware' in str(caught.value.detail), caught.value.detail


class MaskEditHarness:
    def __init__(self, path, monkeypatch, base_size=(1024, 1024), providers=None, base_image=None):
        self.store = ProjectStore(path / 'store', snapshot_delay=0)
        self.project = self.store.create_project('Local edit mask offline')['id']
        self.base = base_image if base_image is not None else Image.new('RGB', base_size, _BASE_RGB)
        self.original = self.store.import_media(self.project, _png_704(self.base), 'original.png', 'image/png')['asset_id']
        reference = self.store.import_media(self.project, _png_704(Image.new('RGB', (8, 8), 'blue')), 'ref.png', 'image/png')
        self.reference = reference['asset_id']
        self.store.apply_mutations(self.project, [
            {'op': 'upsert_node', 'node': {'id': 'source', 'type': 'smart-image', 'images': [{'asset_id': self.original}]}},
            {'op': 'upsert_node', 'node': {'id': 'local', 'type': 'local-edit', 'images': [], 'x': 20, 'mode': 'mask',
                                           'selection': _STROKES, 'maskSourceSize': [1024, 1024]}},
            {'op': 'upsert_edge', 'edge': {'from': 'source', 'to': 'local', 'kind': 'input', 'role': 'original'}},
        ], base_revision=0)
        self.store.flush(self.project)
        self.endpoint = f'/api/project-library/{self.project}'
        self.client = TestClient(main.app, base_url='http://127.0.0.1', headers={'origin': 'http://127.0.0.1'})
        self.runware = RunwareStub(monkeypatch)
        self.downloads = []
        monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', self.store)
        monkeypatch.setattr(main, 'load_api_providers', lambda: [dict(item) for item in (
            [_official_704()] if providers is None else providers)])
        monkeypatch.setattr(main, 'api_headers', lambda **_kwargs: {'Authorization': 'Bearer synthetic-only-704'})

        async def approve(url):
            assert url == _RESULT_URL
            return url, {}, {}

        def result_transport(*_args, **_kwargs):
            def serve(request):
                self.downloads.append(str(request.url))
                return httpx.Response(200, content=self.runware.model_png, headers={'Content-Type': 'image/png'})
            return httpx.AsyncClient(transport=httpx.MockTransport(serve), trust_env=False)

        monkeypatch.setattr(generation, 'ensure_public_generation_target', approve)
        monkeypatch.setattr(generation, '_create_image_transport_client', result_transport)

    def body(self, mask=None, **changes):
        mask = _mask(self.base.size) if mask is None else mask
        return {'original_asset_id': self.original, 'prompt': _PROMPT, 'mode': 'mask',
                'selection': {'type': 'mask', 'mask': _data_url_704(_png_704(mask)), 'preserve_outside': True},
                'size': '1024x1024', 'resolution': '1k', 'feather_radius': 6, 'result_node_id': 'local',
                'base_revision': 1, 'idempotency_key': 'local-edit-704', **changes}

    def submit(self, **changes):
        return self.client.post(self.endpoint + '/local-edit', json=self.body(**changes))

    def canvas(self):
        reply = self.client.get(self.endpoint)
        assert reply.status_code == 200, reply.text
        return reply.json()['canvas']

    def node(self, canvas, node_id):
        return next(item for item in canvas['nodes'] if item['id'] == node_id)

    def history(self, canvas=None):
        return [entry for entry in (canvas or self.canvas())['history'] if entry.get('type') == 'local-edit']

    def image(self, asset_id):
        return Image.open(self.store.media_record(self.project, asset_id)['path']).convert('RGB')


def _connection_mask_request(h, image, *, link=True, source_asset=True, **options):
    asset = h.store.import_media(h.project, _png_704(image), 'local-edit-mask.png', 'image/png',
                                 {'type': 'local_edit_mask', 'mode': 'mask'})['asset_id']
    ops = [{'op': 'upsert_node', 'node': {'id': 'mask-source', 'type': 'smart-image',
                                          'images': [{'asset_id': asset if source_asset else h.reference}]}}]
    if link:
        ops.append({'op': 'upsert_edge', 'edge': {'id': 'mask-edge-717', 'from': 'mask-source', 'to': 'local',
                                                   'kind': 'input', 'role': 'mask'}})
    revision = h.canvas()['revision']
    h.store.apply_mutations(h.project, ops, base_revision=revision)
    h.store.flush(h.project)
    return asset, {'base_revision': h.canvas()['revision'], 'selection': {
        'type': 'mask', 'mask': None, 'preserve_outside': True,
        'mask_source': {'asset_id': asset, 'channel': 'auto', 'invert': False, 'fit': 'reject',
                        'connected_only': False, **options},
    }}


@pytest.fixture
def mask_edit_704(tmp_path, monkeypatch):
    harness = MaskEditHarness(tmp_path, monkeypatch)
    try:
        yield harness
    finally:
        harness.runware.release.set()
        harness.client.close()
        harness.store.close()


def test_717_connected_archived_mask_is_binary_on_wire_and_soft_in_composite(mask_edit_704):
    h = mask_edit_704
    gray = _mask()
    ImageDraw.Draw(gray).rectangle((410, 410, 610, 610), fill=160)
    asset, body = _connection_mask_request(h, gray, connected_only=True)
    brush = _mask(box=(40, 40, 80, 80))
    body['selection']['mask'] = _data_url_704(_png_704(brush))
    reply = h.submit(**body)

    assert reply.status_code == 200, reply.text
    [task] = h.runware.submits
    assert len(task['inputs']['referenceImages']) == 1
    assert _decode_704(task['inputs']['maskImage']).convert('L').tobytes() == _mask().tobytes()
    [record] = h.history()
    assert record['user_mask_asset_id'] == asset and record['mask_asset_id'] != asset
    assert record['selection']['mask_source']['asset_id'] == asset
    output = h.image(record['output_asset_id'])
    assert output.getpixel((55, 55)) == h.base.getpixel((55, 55))
    assert output.getpixel((512, 512)) != _MODEL_RGB
    assert output.getpixel((512, 512)) != h.base.getpixel((512, 512))
    assert h.node(h.canvas(), 'local')['selection'] == _STROKES
    assert 'data:image' not in json.dumps(h.canvas())
    replay = h.submit(**body)
    assert replay.status_code == 200 and replay.json()['replayed'] and len(h.runware.submits) == 1
    body['selection']['mask_source']['invert'] = True
    conflict = h.submit(**body)
    assert conflict.status_code == 409 and len(h.runware.submits) == 1


def _assert_no_model_or_receipt(h):
    assert h.runware.submits == [] and h.runware.checkpoints == [] and h.downloads == []
    assert not (h.store.root / h.project / LOCAL_EDIT_RECEIPTS_NAME).exists()
    assert h.history() == []


def test_717_rejects_all_black_connected_mask_with_brush(mask_edit_704):
    h = mask_edit_704
    _, body = _connection_mask_request(h, Image.new('L', h.base.size))
    body['selection']['mask'] = _data_url_704(_png_704(_mask()))

    response = h.submit(**body)

    assert response.status_code == 400, response.text
    assert response.json()['detail'] == (
        '蒙版里没有白色区域（白色 = 要重绘的区域）；如果你的蒙版用黑色表示重绘，请打开「反相」。')
    _assert_no_model_or_receipt(h)


@pytest.mark.parametrize('case,message', [
    ('unbound', '蒙版'),
    ('different-image', '蒙版'),
    ('changed-pin', '已更换'),
    ('no-alpha', 'Alpha'),
    ('missing-source', '蒙版'),
    ('two-edges', '只能连一张'),
    ('wrong-mode', '蒙版'),
    ('foreign-project', '连入的蒙版无法读取，请重新选择本项目中的图片'),
    ('traversal', '媒体资源标识无效'),
])
def test_717_rejects_unowned_or_unready_mask_before_provider_or_receipt(mask_edit_704, monkeypatch, case, message):
    h = mask_edit_704
    mask = _mask()
    _, body = _connection_mask_request(h, mask, link=case != 'unbound', source_asset=case != 'different-image',
                                       channel='alpha' if case == 'no-alpha' else 'auto')
    # A valid brush cannot make an explicitly invalid connection safe for paid generation.
    body['selection']['mask'] = _data_url_704(_png_704(mask))
    if case in ('foreign-project', 'traversal'):
        asset_id = '../synthetic-mask'
        if case == 'foreign-project':
            other_project = h.store.create_project('Other synthetic project')['id']
            other_mask = _mask(box=(100, 100, 200, 200))
            asset_id = h.store.import_media(other_project, _png_704(other_mask), 'mask.png', 'image/png')['asset_id']
        body['selection']['mask_source']['asset_id'] = asset_id
        open_project = h.store.open_project
        proof_reads = []

        # Mutation guards reject these IDs; simulate an invalid saved binding to exercise submit-time validation.
        def open_with_invalid_mask(project_id, **kwargs):
            opened = open_project(project_id, **kwargs)
            if project_id == h.project:
                if kwargs.get('with_proof') is True:
                    proof_reads.append(opened['canvas']['revision_proof']['epoch'])
                h.node(opened['canvas'], 'mask-source')['images'] = [{'asset_id': asset_id}]
            return opened

        monkeypatch.setattr(h.store, 'open_project', open_with_invalid_mask)
    elif case == 'missing-source':
        del body['selection']['mask_source']
    elif case == 'wrong-mode':
        body.update(mode='modify', selection=[200, 200, 300, 300])
    elif case == 'changed-pin':
        edge = next(e for e in h.canvas()['connections'] if e.get('role') == 'mask')
        h.store.apply_mutations(h.project, [{'op': 'upsert_edge', 'edge': {**edge, 'asset_id': h.reference}}],
                                base_revision=body['base_revision'])
        body['base_revision'] = h.canvas()['revision']
    elif case == 'two-edges':
        h.store.apply_mutations(h.project, [{'op': 'upsert_edge', 'edge': {
            'id': 'second-mask-717', 'from': 'source', 'to': 'local', 'kind': 'input', 'role': 'mask',
        }}], base_revision=body['base_revision'])
        body['base_revision'] = h.canvas()['revision']
    response = h.submit(**body)
    assert response.status_code == 400 and message in response.json()['detail'], response.text
    _assert_no_model_or_receipt(h)
    if case in ('foreign-project', 'traversal'):
        assert h.store.save_status(h.project)['epoch'] in proof_reads


def test_717_rejects_connected_mask_over_upload_limit_without_reading(mask_edit_704, monkeypatch):
    h = mask_edit_704
    asset_id, body = _connection_mask_request(h, _mask())
    mask_path = Path(h.store.media_record(h.project, asset_id)['path'])
    original_stat, original_read = Path.stat, Path.read_bytes
    read_mask = False

    def stat(path, *args, **kwargs):
        result = original_stat(path, *args, **kwargs)
        if path == mask_path:
            return stat_result((*result[:6], _MAX_UPLOAD_BYTES + 1, *result[7:]))
        return result

    def read_bytes(path):
        nonlocal read_mask
        if path == mask_path:
            read_mask = True
            raise OSError('test must not read an oversized mask')
        return original_read(path)

    monkeypatch.setattr(Path, 'stat', stat)
    monkeypatch.setattr(Path, 'read_bytes', read_bytes)
    response = h.submit(**body)

    _assert_no_model_or_receipt(h)
    assert not read_mask, 'oversized connected mask reached read_bytes()'
    assert response.status_code == 400, response.text
    assert response.json()['detail'] == '连入的蒙版文件过大，超过单个上传文件的大小上限'


def test_704_mask_mode_settles_new_output_preserving_outside_and_upstream(mask_edit_704, monkeypatch):
    h = mask_edit_704
    monkeypatch.setattr(soon_runware, 'uuid', SimpleNamespace(uuid4=lambda: '12345678-1234-4123-8123-123456789abc'))
    response = h.submit()

    assert response.status_code == 200, response.text
    [task] = h.runware.submits
    # #707：固定 UUID 后对照 8b1d2a88 的原始 POST，续取依据只能留在本地。
    [body] = h.runware.request_bodies
    assert len(body) == 5128
    assert hashlib.sha256(body).hexdigest() == '570eaec808df640c88173d93f61a1717dcacb45feb2b431e10f1bef598a242ff'
    assert task['model'] == 'google:gemini-nano-banana@3' and (task['width'], task['height']) == (1024, 1024)
    assert len(task['inputs']['referenceImages']) == 1
    assert _decode_704(task['inputs']['maskImage']).convert('L').tobytes() == _mask().tobytes()
    assert h.downloads == [_RESULT_URL]
    canvas = h.canvas()
    assert h.node(canvas, 'source')['images'] == [{'asset_id': h.original}]
    output_id = h.node(canvas, 'local')['images'][0]['asset_id']
    # The browser's strokes stay on the node so the user can adjust and resubmit without redrawing.
    assert h.node(canvas, 'local')['selection'] == _STROKES
    output = h.image(output_id)
    # Feathering stays inside the mask: every changed pixel lies within the white rectangle.
    assert ImageChops.difference(output, h.base).getbbox() == _BOX
    assert output.getpixel((512, 512)) == _MODEL_RGB and output.getpixel((10, 10)) == _BASE_RGB
    [record] = h.history(canvas)
    assert record['mode'] == 'mask' and record['status'] == 'succeeded' and record['output_asset_id'] == output_id
    assert record['upstream_task_id'] == task['taskUUID'] and record['model'] == _NB3
    assert record['selection'] == {'type': 'mask', 'preserve_outside': True}
    assert is_persisted_local_edit_mask(h.store.media_record(h.project, record['mask_asset_id']))
    assert 'data:image' not in json.dumps(canvas) and 'data:image' not in Path(
        h.store.root, h.project, 'local-edit-receipts.json').read_text('utf-8')

    replay = h.submit()
    assert replay.status_code == 200 and replay.json()['replayed'] is True, replay.text
    assert len(h.runware.submits) == 1


def test_715_transparent_original_keeps_its_bytes_and_submits_only_the_binary_mask(tmp_path, monkeypatch):
    original = Image.new('RGBA', (1024, 1024), (*_BASE_RGB, 0))
    ImageDraw.Draw(original).rectangle((256, 256, 767, 767), fill=(*_BASE_RGB, 255))
    original_png = _png_704(original)
    mask = _mask()
    h = MaskEditHarness(tmp_path, monkeypatch, base_image=original)
    try:
        response = h.client.post(h.endpoint + '/local-edit', json=h.body(mask=mask))
        assert response.status_code == 200, response.text
        [task] = h.runware.submits
        wire_mask = task['inputs']['maskImage']
        assert wire_mask == _data_url_704(_png_704(mask))
        [wire_original] = task['inputs']['referenceImages']
        assert _decode_704(wire_original).getchannel('A').tobytes() == original.getchannel('A').tobytes()
        stored = h.client.get(f'{h.endpoint}/media/{h.original}')
        assert stored.status_code == 200 and stored.content == original_png
    finally:
        h.client.close()
        h.store.close()


def test_704_preserve_off_keeps_the_model_result(mask_edit_704):
    h = mask_edit_704
    body = h.body()
    body['selection']['preserve_outside'] = False
    response = h.client.post(h.endpoint + '/local-edit', json=body)

    assert response.status_code == 200, response.text
    output_id = h.node(h.canvas(), 'local')['images'][0]['asset_id']
    assert h.image(output_id).getcolors() == [(1024 * 1024, _MODEL_RGB)]


@pytest.mark.parametrize('case,message', [
    ('black-mask', '白色'), ('jpeg-mask', 'PNG'), ('references', '参考'), ('small-base', '像素'), ('no-channel', 'Runware'),
])
def test_704_mask_mode_rejects_before_admission(tmp_path, monkeypatch, case, message):
    h = MaskEditHarness(tmp_path, monkeypatch, base_size=(800, 800) if case == 'small-base' else (1024, 1024),
                        providers=[] if case == 'no-channel' else None)
    try:
        body = h.body(mask=Image.new('L', (1024, 1024), 0) if case == 'black-mask' else None)
        if case == 'jpeg-mask':
            body['selection']['mask'] = _data_url_704(_png_704(_mask().convert('RGB'), 'JPEG'), 'image/jpeg')
        if case == 'references':
            h.store.apply_mutations(h.project, [
                {'op': 'upsert_node', 'node': {'id': 'ref', 'type': 'smart-image', 'images': [{'asset_id': h.reference}]}},
                {'op': 'upsert_edge', 'edge': {'from': 'ref', 'to': 'local', 'kind': 'input', 'role': 'reference'}},
            ], base_revision=1)
            body.update(reference_asset_ids=[h.reference], base_revision=2)
        response = h.client.post(h.endpoint + '/local-edit', json=body)

        assert response.status_code == 400 and message in json.dumps(response.json(), ensure_ascii=False), response.text
        assert h.runware.submits == [] and h.history() == []
    finally:
        h.client.close()
        h.store.close()


@pytest.mark.parametrize('scenario', ['ready', 'timeout', 'no-id'])
def test_707_durable_runware_mask_restart(mask_edit_704, tmp_path, monkeypatch, scenario):
    h = mask_edit_704
    h.runware.release.clear()
    crash_root = tmp_path / 'crash-704'
    with ThreadPoolExecutor(max_workers=1) as pool:
        job = pool.submit(h.submit)
        try:
            assert h.runware.entered.wait(10)
            shutil.copytree(Path(h.store.root), crash_root)
        finally:
            h.runware.release.set()
        assert job.result(timeout=15).status_code == 200
    [task] = h.runware.submits
    receipts = json.loads((crash_root / h.project / 'local-edit-receipts.json').read_text('utf-8'))['receipts']
    [record] = receipts.values()
    assert record['state'] == 'running' and record['receipt']['history']['upstream_task_id'] == task['taskUUID']

    assert set(record['mask_recovery']) == {
        'source_id', 'identity', 'model_input_asset_id', 'mask_asset_id', 'weight_asset_id', 'soft'}
    assert len(bytes.fromhex(record['mask_recovery']['identity'])) == 32
    if scenario == 'no-id':
        record['receipt']['history'].pop('upstream_task_id')
        (crash_root / h.project / LOCAL_EDIT_RECEIPTS_NAME).write_text(
            json.dumps({'receipts': receipts}), encoding='utf-8')

    queries = []

    def query(request):
        queries.append((request.method, str(request.url)))
        if scenario == 'timeout':
            return httpx.Response(200, json={'status': 'processing'})
        return httpx.Response(200, json={'data': [{'taskUUID': task['taskUUID'], 'imageURL': _RESULT_URL}]})

    monkeypatch.setattr(soon_runware, '_nb3_client', lambda *_: httpx.AsyncClient(
        transport=httpx.MockTransport(query), trust_env=False))
    monkeypatch.setattr(soon_runware, 'runware_nb3_poll', h.runware.real_poll)
    monkeypatch.setattr(generation, 'RESPONSES_POLL_INTERVAL', 0.01)
    monkeypatch.setattr(generation, 'RESPONSES_POLL_MAX_SECONDS', 0.15)
    restarted_store = ProjectStore(crash_root, snapshot_delay=0)
    monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', restarted_store)
    try:
        with TestClient(main.app, base_url='http://127.0.0.1', headers={'origin': 'http://127.0.0.1'}) as restarted:
            deadline = time.monotonic() + 10
            while True:
                opened = restarted.get(h.endpoint).json()['canvas']
                if not h.node(opened, 'local').get('pendingTasks') or time.monotonic() >= deadline:
                    break
                time.sleep(0.02)
            [entry] = h.history(opened)
            replay = restarted.post(h.endpoint + '/local-edit', json=h.body())
            assert len(h.runware.submits) == 1
            assert not h.node(opened, 'local').get('pendingTasks')
            expected_get = ('GET', 'https://api.soonstudio.ai/runware/requests/' + task['taskUUID'])
            if scenario == 'ready':
                assert entry['status'] == 'succeeded', entry
                assert queries == [expected_get] and h.downloads == [_RESULT_URL] * 2
                assert replay.status_code == 200 and replay.json()['replayed']
                assert entry['upstream_task_id'] == task['taskUUID']
                [direct] = h.history()
                assert h.node(opened, 'local')['images'][0]['asset_id'] == entry['output_asset_id']
                assert entry['output_asset_id'] == direct['output_asset_id']
            else:
                assert replay.status_code == 409 and replay.json()['detail']['code'] == 'local_edit_submission_unknown'
                assert '可能已扣费' in replay.json()['detail']['message'] and entry['submission_unknown'] is True
                assert h.downloads == [_RESULT_URL]
                if scenario == 'timeout':
                    assert queries and set(queries) == {expected_get}
                    assert entry['upstream_task_id'] == task['taskUUID']
                else:
                    assert not queries and not entry.get('upstream_task_id')
    finally:
        restarted_store.close()


def test_704_rejected_submit_withdraws_the_recorded_task(mask_edit_704):
    h = mask_edit_704
    h.runware.status = 401
    response = h.submit()

    assert response.status_code >= 400 and len(h.runware.submits) == 1, response.text
    assert response.json()['detail']['submission_unknown'] is False
    [record] = h.history()
    assert record['status'] == 'failed' and 'upstream_task_id' not in record
