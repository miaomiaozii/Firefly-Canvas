"""#560 C: production ASGI routes and the actual provider wire payload."""
import base64
from email import policy
from email.parser import BytesParser
import io
import json
from pathlib import Path
import time

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

import main
from app.services import generation
from firefly_projects import ProjectStore


NAMES = ('face_mask.png', 'FACE_MASK.PNG', '人脸_mask.png', 'face.png', 'mask.png', 'face_mask2.png', 'face_mask.jpg')
MODES = ('openai', 'openai-json')
GEN = '/v1/images/generations'
EDIT = '/v1/images/edits'


def _mask_560_image_bytes(index, name='image.png'):
    fmt = 'JPEG' if name.endswith('.jpg') else 'PNG'
    buf = io.BytesIO()
    Image.new('RGB' if fmt == 'JPEG' else 'RGBA', (128, 128), (index, 91, 103)).save(buf, format=fmt)
    return buf.getvalue()


def _mask_560_data_url_bytes(value):
    assert value.startswith('data:image/')
    return base64.b64decode(value.split(',', 1)[1], validate=True)


class ProviderHarness:
    def __init__(self, monkeypatch, tmp_path):
        self.posts = []
        self.before_transport = lambda: None
        self.store = ProjectStore(tmp_path / 'store', snapshot_delay=0)
        self.project = self.store.create_project('Offline #560')['id']
        self.endpoint = f'/api/project-library/{self.project}'
        self.client = TestClient(main.app, base_url='http://127.0.0.1', headers={'origin': 'http://127.0.0.1'})
        self.assets = tmp_path / 'assets'
        self.output = self.assets / 'output'
        self.output.mkdir(parents=True)
        self.model = 'test-image-560'
        self.provider = {
            'id': 'test-560', 'name': 'Offline #560', 'base_url': 'https://image-560.invalid/v1',
            'enabled': True, 'protocol': 'openai', 'image_request_mode': 'openai',
            'image_models': [self.model], 'image_model_capabilities': {self.model: {
                'sizes': ['1024x1024'], 'aspect_ratios': ['1:1'], 'resolutions': ['1k'], 'max_reference_images': 20,
            }},
        }
        self.store.apply_mutations(self.project, [
            {'op': 'upsert_node', 'node': {'id': 'result', 'type': 'smart-image', 'images': []}},
        ], base_revision=0)
        monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', self.store)
        monkeypatch.setattr(main, 'ASSETS_DIR', self.assets)
        monkeypatch.setattr(main, 'OUTPUT_OUTPUT_DIR', str(self.output))
        monkeypatch.setattr(main, 'load_api_providers', lambda: [self.provider.copy()])
        monkeypatch.setattr(main, 'api_headers', lambda **_: {'Authorization': 'Bearer offline-560'})
        monkeypatch.setattr(generation, '_create_image_transport_client', self.transport)
        monkeypatch.setattr(generation, '_create_upstream_async_client', self.transport)

    def transport(self, *_args, **_kwargs):
        self.before_transport()
        return httpx.AsyncClient(transport=httpx.MockTransport(self.receive), trust_env=False)

    def receive(self, request):
        assert request.url.host == 'image-560.invalid', request.url
        assert request.method == 'POST', request.method
        content_type = request.headers['content-type']
        if content_type.startswith('multipart/form-data'):
            message = BytesParser(policy=policy.default).parsebytes(
                f'Content-Type: {content_type}\r\n\r\n'.encode() + request.content)
            images, masks = [], []
            for part in message.iter_parts():
                field = part.get_param('name', header='Content-Disposition')
                if field == 'image':
                    images.append(part.get_payload(decode=True))
                elif field == 'mask':
                    masks.append(part.get_payload(decode=True))
        else:
            payload = json.loads(request.content)
            refs = payload.get('extra_body', {}).get('image', [])
            if self.provider['protocol'] == 'minimax':
                refs = [item['image_url'] for item in payload.get('images', [])]
            images = ([payload['image_url']] if self.provider['image_request_mode'] == 'fal'
                      else [_mask_560_data_url_bytes(ref) for ref in refs])
            masks = ([payload['mask']] if 'mask' in payload else [])
        self.posts.append((request.method, request.url.path, images, masks))
        return httpx.Response(200, json={'data': [{'b64_json': base64.b64encode(_mask_560_image_bytes(200)).decode()}]})

    def asset(self, name, content, **fields):
        (self.assets / name).write_bytes(content)
        return {'url': '/assets/' + name, 'name': name, 'kind': 'image', **fields}

    def import_asset(self, name, content, source=None):
        mime = 'image/jpeg' if name.endswith('.jpg') else 'image/png'
        return self.store.import_media(self.project, content, name, mime, source)['asset_id']

    def online(self, refs):
        return self.client.post('/api/online-image', json={
            'prompt': 'Offline #560', 'provider_id': self.provider['id'], 'model': self.model,
            'reference_images': refs,
        })

    def canvas(self):
        return self.store.open_project(self.project)['canvas']

    def project_image(self, asset_ids):
        return self.client.post(self.endpoint + '/image-generation-tasks', json={
            'prompt': 'Offline #560', 'routing_mode': 'manual', 'provider_id': self.provider['id'], 'model': self.model,
            'reference_asset_ids': asset_ids, 'result_node_id': 'result', 'base_revision': self.canvas()['revision'],
        })

    def finished(self, response):
        assert response.status_code == 202, response.text
        task_id = response.json()['task_id']
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            reply = self.client.get(f'/api/canvas-image-tasks/{task_id}')
            assert reply.status_code == 200, reply.text
            task = reply.json()
            if task['status'] in {'succeeded', 'failed', 'cancelled'}:
                return task
            time.sleep(0.02)
        pytest.fail(f'Image task did not finish: {task}')

    def connect_local_edit(self, original, references):
        self.store.apply_mutations(self.project, [
            {'op': 'upsert_node', 'node': {'id': 'original', 'type': 'smart-image', 'images': [{'asset_id': original}]}},
            {'op': 'upsert_node', 'node': {'id': 'refs', 'type': 'smart-image', 'images': references}},
            {'op': 'upsert_node', 'node': {'id': 'local', 'type': 'local-edit', 'images': []}},
            {'op': 'upsert_edge', 'edge': {'from': 'original', 'to': 'local', 'kind': 'input', 'role': 'original'}},
            {'op': 'upsert_edge', 'edge': {'from': 'refs', 'to': 'local', 'kind': 'input', 'role': 'references'}},
        ], base_revision=self.canvas()['revision'])

    def local_edit(self, original, references, *, mode='modify', **fields):
        return self.client.post(self.endpoint + '/local-edit', json={
            'original_asset_id': original, 'reference_asset_ids': references, 'prompt': 'Offline #560',
            'mode': mode, 'selection': [16, 16, 80, 80], 'aspect_ratio': '1:1', 'size': '1024x1024',
            'resolution': '1k', 'result_node_id': 'local', 'base_revision': self.canvas()['revision'], **fields,
        })


@pytest.fixture
def h(tmp_path, monkeypatch):
    harness = ProviderHarness(monkeypatch, tmp_path)
    try:
        yield harness
    finally:
        harness.client.close()
        harness.store.close()


@pytest.mark.parametrize('mode', MODES)
@pytest.mark.parametrize('name', NAMES)
def test_project_reference_filename_never_selects_mask_semantics(h, mode, name):
    h.provider['image_request_mode'] = mode
    content = _mask_560_image_bytes(NAMES.index(name), name)
    task = h.finished(h.project_image([h.import_asset(name, content)]))
    assert task['status'] == 'succeeded', task
    assert h.posts == [('POST', GEN if mode == 'openai-json' else EDIT, [content], [])], [
        (method, path, len(refs), len(masks)) for method, path, refs, masks in h.posts]


@pytest.mark.parametrize('mode', (*MODES, 'minimax'))
def test_explicit_mask_and_ordered_reference_payload(h, mode):
    if mode == 'minimax':
        h.provider['protocol'] = mode
    else:
        h.provider['image_request_mode'] = mode
    first, mask, second = (_mask_560_image_bytes(i) for i in range(10, 13))
    response = h.online([
        h.asset('face_mask.png', first),
        h.asset('plain.png', mask, role='mask'),  # Old canvas mask records already had role, but no source ID.
        h.asset('SECOND_MASK.PNG', second, role='reference'),
    ])
    assert response.status_code == 200, response.text
    assert h.posts == [('POST', GEN if mode == 'openai-json' else EDIT, [first, second], [mask] if mode == 'openai' else [])], [
        (method, path, len(refs), len(masks)) for method, path, refs, masks in h.posts]


@pytest.mark.parametrize('mode', MODES)
def test_reference_lost_after_valid_admission_never_sends_partial_post(h, mode):
    h.provider['image_request_mode'] = mode
    first, second = _mask_560_image_bytes(21), _mask_560_image_bytes(22)
    asset_ids = [h.import_asset('first.png', first), h.import_asset('second.png', second)]
    control = h.finished(h.project_image(asset_ids))
    assert control['status'] == 'succeeded', control
    assert h.posts == [('POST', GEN if mode == 'openai-json' else EDIT, [first, second], [])]
    h.posts.clear()
    # The same valid, registered inputs pass admission; the disk failure only happens in the worker.
    lost = Path(h.store.media_record(h.project, asset_ids[1])['path'])
    h.before_transport = lambda: lost.unlink(missing_ok=True)
    task = h.finished(h.project_image(asset_ids))
    assert h.posts == [], [(method, path, len(refs)) for method, path, refs, _ in h.posts]
    assert task['status'] == 'failed', task
    assert '参考图' in task['error'] or '项目媒体不存在' in task['error'], task


@pytest.mark.parametrize('mode', MODES)
def test_legacy_untyped_reference_is_not_silently_discarded(h, mode):
    h.provider['image_request_mode'] = mode
    first, legacy = _mask_560_image_bytes(18), _mask_560_image_bytes(19)
    response = h.online([
        h.asset('typed.png', first),
        {'url': 'data:image/png;base64,' + base64.b64encode(legacy).decode(), 'name': 'unknown_mask.png'},
    ])
    if mode == 'openai-json':
        assert response.status_code == 200, response.text
        assert h.posts == [('POST', GEN, [first, legacy], [])], [len(post[2]) for post in h.posts]
    else:
        assert h.posts == [], [len(post[2]) for post in h.posts]
        assert response.status_code == 400, response.text
        assert '参考图' in response.text


def test_fal_single_input_rejects_extra_reference_before_post(h):
    h.provider['image_request_mode'] = 'fal'
    first = 'https://refs.invalid/a.png'
    control = h.online([{'url': first}])
    assert control.status_code == 200, control.text
    assert h.posts == [('POST', '/fal/' + h.model, [first], [])]
    h.posts.clear()
    rejected = h.online([{'url': first}, {'url': 'https://refs.invalid/b.png'}])
    assert h.posts == [], h.posts
    assert rejected.status_code == 400, rejected.text
    assert '参考图' in rejected.text


def test_minimax_reference_limit_fails_without_sending_truncated_paid_request(h):
    h.provider['protocol'] = 'minimax'
    refs = [h.asset(f'{i}.png', _mask_560_image_bytes(i)) for i in range(16)]
    control = h.online(refs)
    assert control.status_code == 200, control.text
    assert h.posts == [('POST', EDIT, [_mask_560_image_bytes(i) for i in range(16)], [])]
    h.posts.clear()
    reply = h.online([*refs, h.asset('one-more.png', _mask_560_image_bytes(16))])
    assert h.posts == [], [(method, path, len(images)) for method, path, images, _ in h.posts]
    assert reply.status_code == 400, reply.text
    assert '参考图' in reply.text


@pytest.mark.parametrize('mode', MODES)
def test_local_edit_mask_on_reference_socket_fails_before_post(h, mode):
    h.provider['image_request_mode'] = mode
    original = h.import_asset('original.png', _mask_560_image_bytes(43))
    mask = h.import_asset('plain.png', _mask_560_image_bytes(2))
    reference = h.import_asset('reference.png', _mask_560_image_bytes(3))
    h.connect_local_edit(original, [{'asset_id': mask, 'role': 'mask'}, {'asset_id': reference}])
    control = h.local_edit(original, [reference], idempotency_key='valid-crop')
    assert control.status_code == 200, control.text
    [(method, path, images, masks)] = h.posts
    assert (method, path, len(images), masks) == ('POST', GEN if mode == 'openai-json' else EDIT, 2, [])
    assert Image.open(io.BytesIO(images[0])).size == (64, 64)
    assert images[1] == _mask_560_image_bytes(3)
    h.posts.clear()
    rejected = h.local_edit(original, [reference, mask], idempotency_key='reject-mask')
    assert h.posts == [], [(method, path, len(images)) for method, path, images, _ in h.posts]
    assert rejected.status_code == 400, rejected.text
    assert '这是蒙版，请连到「蒙版」输入口' in rejected.text


@pytest.mark.parametrize('mode', MODES)
def test_recorded_retain_mask_cannot_be_used_as_roleless_reference(h, mode):
    h.provider['image_request_mode'] = mode
    original_bytes, reference_bytes = _mask_560_image_bytes(50), _mask_560_image_bytes(51)
    original = h.import_asset('full.png', original_bytes)
    reference = h.import_asset('reference.png', reference_bytes)
    h.connect_local_edit(original, [{'asset_id': reference}])
    control = h.local_edit(original, [reference], mode='retain', idempotency_key='valid-retain',
                           selection={'type': 'polygon', 'points': [[5, 5], [60, 5], [60, 60], [5, 60]]})
    assert control.status_code == 200, control.text
    [(method, path, images, masks)] = h.posts
    provider_path = GEN if mode == 'openai-json' else EDIT
    assert (method, path, images, masks) == ('POST', provider_path, [original_bytes, reference_bytes], [])
    node = control.json()['node']
    mask_asset = node['mask_asset_id']
    assert h.store.media_record(h.project, mask_asset)['source']['type'] == 'local_edit_mask'
    h.posts.clear()
    rejected = h.project_image([reference, mask_asset])
    if rejected.status_code == 202:
        task = h.finished(rejected)
        assert h.posts == [], [(method, path, len(images), len(masks)) for method, path, images, masks in h.posts]
        assert task['status'] == 'failed', task
    else:
        assert rejected.status_code == 400, rejected.text
        assert h.posts == []


@pytest.mark.parametrize('mode', MODES)
def test_shared_asset_id_does_not_prove_a_legacy_mask(h, mode):
    h.provider['image_request_mode'] = mode
    content = _mask_560_image_bytes(55)
    asset_id = h.import_asset('same.png', content, {'type': 'local_edit_mask'})
    assert asset_id == h.import_asset('reference.png', content, {'type': 'canvas_upload'})
    task = h.finished(h.project_image([asset_id]))
    assert task['status'] == 'succeeded', task
    assert h.posts == [('POST', GEN if mode == 'openai-json' else EDIT, [content], [])]


@pytest.mark.parametrize('mode', MODES)
def test_openai_reference_limit_fails_without_sending_truncated_paid_request(h, mode):
    h.provider['image_request_mode'] = mode
    refs = [h.asset(f'{i}.png', _mask_560_image_bytes(i)) for i in range(21)]
    control = h.online(refs[:-1])
    assert control.status_code == 200, control.text
    assert h.posts == [('POST', GEN if mode == 'openai-json' else EDIT, [_mask_560_image_bytes(i) for i in range(20)], [])]
    h.posts.clear()
    rejected = h.online(refs)
    assert h.posts == [], [(method, path, len(images)) for method, path, images, _ in h.posts]
    assert rejected.status_code == 400, rejected.text
    assert '参考图' in rejected.text


@pytest.mark.parametrize('mode', MODES)
def test_roleless_local_edit_mask_identified_by_connected_legacy_node_record(h, mode):
    h.provider['image_request_mode'] = mode
    original = h.import_asset('original.png', _mask_560_image_bytes(60))
    mask = h.import_asset('neutral.png', _mask_560_image_bytes(61))
    reference = h.import_asset('reference.png', _mask_560_image_bytes(62))
    h.connect_local_edit(original, [])
    h.store.apply_mutations(h.project, [
        {'op': 'upsert_node', 'node': {'id': 'refs', 'type': 'local-edit', 'mode': 'retain', 'mask_asset_id': mask,
                                      'images': [{'asset_id': mask}, {'asset_id': reference, 'source_media_id': original}]}},
    ], base_revision=h.canvas()['revision'])
    control = h.local_edit(original, [reference], idempotency_key='legacy-reference-control')
    assert control.status_code == 200, control.text
    [(method, path, images, masks)] = h.posts
    assert (method, path, len(images), masks) == ('POST', GEN if mode == 'openai-json' else EDIT, 2, [])
    assert images[1] == _mask_560_image_bytes(62)
    h.posts.clear()
    rejected = h.local_edit(original, [reference, mask], idempotency_key='legacy-mask')
    assert h.posts == [], [(method, path, len(images)) for method, path, images, _ in h.posts]
    assert rejected.status_code == 400, rejected.text
