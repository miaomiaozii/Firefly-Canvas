"""#619: inspect reference bytes from the real project route at the HTTPX boundary."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import pytest


SEEDREAM = 'seedream-v5.5'
OTHER_MODEL = 'offline-image-control'
TOKEN = 'synthetic-offline-619'
INPUT_SIZES = ((8256, 5504), (7631, 5088), (8500, 128), (4096, 4096))


@pytest.fixture(scope='module')
def observations(tmp_path_factory):
    root = tmp_path_factory.mktemp('seedream-619')
    home = root / 'home'
    home.mkdir()
    # Do not inherit user credentials, proxies, Python paths, or runtime settings.
    env = {key: os.environ[key] for key in ('SYSTEMROOT', 'WINDIR') if key in os.environ}
    env.update({
        'HOME': str(home), 'USERPROFILE': str(home),
        'APPDATA': str(home), 'LOCALAPPDATA': str(home),
        'TEMP': str(root), 'TMP': str(root), 'TMPDIR': str(root),
        'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONUTF8': '1',
        'FIREFLY_TEST_MODE': '1', 'FIREFLY_PORT': '40619',
        'FIREFLY_RUNTIME_ROOT': str(root / 'runtime'),
        'FIREFLY_PROJECTS_ROOT': str(root / 'projects'),
    })
    result_file = root / 'observations.json'
    # Running from a detached checkout may load this test by absolute path to keep its source pristine.
    source = Path.cwd()
    if not (source / 'main.py').is_file():
        source = Path(__file__).resolve().parents[1]
    process = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), str(result_file)],
        cwd=source, env=env, capture_output=True, encoding='utf-8', timeout=60,
    )
    assert process.returncode == 0, process.stdout + process.stderr
    return json.loads(result_file.read_text(encoding='utf-8'))


@pytest.mark.parametrize('transport', ['json', 'multipart'])
def test_seedream_resizes_wire_references_and_reports_target_dimensions(observations, transport):
    run = observations[transport]
    sources = observations['originals']
    uploads = run['uploads']
    assert len(uploads) == len(sources)
    assert run['stored_sha256'] == [source['sha256'] for source in sources]
    assert run['byte_identical'][-2], 'The in-budget 4096×4096 reference changed in transit'

    sent_sizes = [item['size'] for item in uploads[:-2]]
    assert all(w * h <= 35_000_000 and max(w, h) <= 8192 for w, h in sent_sizes), (
        f'{transport} uploaded out-of-budget references: {sent_sizes}'
    )
    history = run['history']
    report, = history['reference_preparation']
    if transport == 'multipart':
        assert report['transport'] == 'multipart'
    changed = [row for row in report['reference_rows'] if row['changed']]
    assert len(changed) == len(sent_sizes)
    note = history['reference_note']
    assert re.search(r'参考图|本次请求', note) and re.search(r'缩小|压缩', note)
    for source, (w, h), row in zip(sources[:-2], sent_sizes, changed, strict=True):
        ow, oh = source['size']
        assert abs((w * oh) / (h * ow) - 1) < 0.005
        assert (row['from_width'], row['from_height']) == (ow, oh)
        assert (row['width'], row['height']) == (w, h)
        assert re.search(rf'(?<!\d){w}\s*[×xX]\s*{h}(?!\d)', note), note


@pytest.mark.parametrize('transport', ['json', 'multipart'])
def test_in_budget_seedream_webp_remains_byte_identical(observations, transport):
    run = observations[transport]
    assert run['byte_identical'][-1], 'A reference inside the pixel and byte budgets was re-encoded'
    assert run['uploads'][-1] == observations['originals'][-1]


def test_non_seedream_uploads_even_oversized_references_byte_identically(observations):
    run = observations['non-seedream']
    assert run['byte_identical'] == [True] * len(INPUT_SIZES)
    assert run['stored_sha256'] == [source['sha256'] for source in observations['originals']]
    assert not run['history'].get('reference_preparation')
    assert not run['history'].get('reference_note')


def test_seedream_multipart_413_retry_stays_within_pixel_budget(observations):
    run = observations['multipart-413']
    first, retry = run['attempts']
    ow, oh = observations['originals'][1]['size']
    for attempt in (first, retry):
        upload, = attempt['uploads']
        w, h = upload['size']
        assert w * h <= 35_000_000 and max(w, h) <= 8192, upload['size']
        assert abs((w * oh) / (h * ow) - 1) < 0.005
    assert retry['body_bytes'] < first['body_bytes']
    assert run['stored_sha256'] == [source['sha256'] for source in observations['originals']]
    report, = run['history']['reference_preparation']
    assert report['resubmits'] == 1 and report['rejected_body_bytes'] == [first['body_bytes']]
    row, = report['reference_rows']
    assert [row['width'], row['height']] == retry['uploads'][0]['size']


def _run_offline(result_file):
    import asyncio
    import base64
    from email import policy
    from email.parser import BytesParser
    import hashlib
    import io
    import selectors
    import socket
    from threading import Event
    from unittest.mock import patch

    class NoIOSelector(selectors.SelectSelector):
        def __init__(self):
            super().__init__()
            self.wakeup = Event()

        def select(self, timeout=None):
            assert not self.get_map(), 'Unexpected I/O in offline loop'
            self.wakeup.wait(timeout)
            self.wakeup.clear()
            return []

    class NoIOLoop(asyncio.SelectorEventLoop):
        def __init__(self):
            self.offline_selector = NoIOSelector()
            super().__init__(selector=self.offline_selector)

        # Use an event for cross-thread wakeups, not Windows' loopback socketpair.
        def _make_self_pipe(self):
            pass

        def _close_self_pipe(self):
            pass

        def _write_to_self(self):
            self.offline_selector.wakeup.set()

    def deny_socket(event, _args):
        if event.startswith('socket.'):
            raise AssertionError(f'Offline transport attempted {event}')

    def image_bytes(size, color, image_format, **options):
        with Image.new('L', size, color) as image, io.BytesIO() as buffer:
            image.save(buffer, format=image_format, **options)
            return buffer.getvalue()

    def fingerprint(data):
        with Image.open(io.BytesIO(data)) as image:
            return {'size': list(image.size), 'sha256': hashlib.sha256(data).hexdigest()}

    socket.gethostname = lambda: 'offline-619'
    sys.addaudithook(deny_socket)
    socket.has_ipv6 = False  # urllib3 otherwise probes IPv6 with a real socket on import.
    sys.path.insert(0, str(Path.cwd()))
    import httpx
    from PIL import Image

    from app.core import provider_key_env

    cases = {
        'json': ('offline-json', 'provider.invalid', SEEDREAM),
        'multipart': ('offline-soon', 'api.soonstudio.ai', SEEDREAM),
        'multipart-413': ('offline-soon', 'api.soonstudio.ai', SEEDREAM),
        'non-seedream': ('offline-json', 'provider.invalid', OTHER_MODEL),
    }
    providers = {}
    for provider_id, host, model in cases.values():
        provider = providers.setdefault(provider_id, {
            'id': provider_id, 'name': provider_id, 'enabled': True, 'protocol': 'openai',
            'image_request_mode': 'openai-json', 'base_url': f'https://{host}/v1', 'image_models': [],
        })
        if model not in provider['image_models']:
            provider['image_models'].append(model)
        os.environ[provider_key_env(provider_id)] = TOKEN
    provider_file = Path(os.environ['FIREFLY_RUNTIME_ROOT']) / 'data' / 'api_providers.json'
    provider_file.parent.mkdir(parents=True, exist_ok=True)
    provider_file.write_text(json.dumps(list(providers.values())), encoding='utf-8')

    import main
    from app.services import generation
    from firefly_projects import ProjectStore

    assert Path(main.__file__).resolve().parent == Path.cwd().resolve()
    original_client = generation._create_image_transport_client
    store = main.FIREFLY_PROJECT_STORE
    assert store.root == Path(os.environ['FIREFLY_PROJECTS_ROOT']).resolve()
    assert Path(main.API_PROVIDERS_FILE) == provider_file
    project_id = store.create_project('Synthetic #619')['id']
    asset_ids, originals, source_bytes = [], [], []
    for index, size in enumerate(INPUT_SIZES):
        source = image_bytes(size, 35 + index * 45, 'JPEG', quality=85)
        source_bytes.append(source)
        originals.append(fingerprint(source))
        assert tuple(originals[-1]['size']) == size
        asset_ids.append(store.import_media(project_id, source, f'reference-{index}.jpg', 'image/jpeg')['asset_id'])
    webp = image_bytes((512, 384), 120, 'WEBP', lossless=True)
    source_bytes.append(webp)
    originals.append(fingerprint(webp))
    asset_ids.append(store.import_media(project_id, webp, 'reference-small.webp', 'image/webp')['asset_id'])
    output = base64.b64encode(image_bytes((16, 12), 170, 'PNG')).decode('ascii')

    async def exercise():
        result = {'originals': originals}
        main.GLOBAL_LOOP = asyncio.get_running_loop()
        origin = 'http://127.0.0.1:40619'
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url=origin,
                                     headers={'origin': origin}, trust_env=False, verify=False) as browser:
            for case, (provider_id, host, model) in cases.items():
                retry_on_413 = case == 'multipart-413'
                expected_attempts = 2 if retry_on_413 else 1
                selected = slice(1, 2) if retry_on_413 else slice(0, len(INPUT_SIZES) if case == 'non-seedream' else None)
                selected_ids = asset_ids[selected]
                selected_bytes = source_bytes[selected]
                attempts, wire_errors = [], []

                def receive(request):
                    try:
                        assert len(attempts) < expected_attempts, f'Unexpected provider request: {request.url}'
                        assert request.method == 'POST' and request.url.host == host
                        assert request.headers['authorization'] == f'Bearer {TOKEN}'
                        assert int(request.headers['content-length']) == len(request.content)
                        content_type = request.headers['content-type']
                        capture = result_file.with_name(f'{case}-{len(attempts) + 1}.body')
                        capture.write_bytes(request.content)
                        if case.startswith('multipart'):
                            assert str(request.url) == f'https://{host}/v1/images/edits?async=true'
                            assert request.headers['x-studio-request-model'] == model
                            assert content_type.startswith('multipart/form-data;')
                            parts = BytesParser(policy=policy.default).parsebytes(
                                b'Content-Type: ' + content_type.encode('ascii') + b'\r\n\r\n' + request.content,
                            )
                            assert parts.is_multipart()
                            fields = [(part.get_param('name', header='content-disposition'), part)
                                      for part in parts.iter_parts()]
                            assert [part.get_payload(decode=True) for name, part in fields if name == 'model'] == [model.encode('ascii')]
                            images = [part.get_payload(decode=True) for name, part in fields if name == 'image']
                        else:
                            assert str(request.url) == f'https://{host}/v1/images/generations'
                            assert content_type == 'application/json'
                            body = json.loads(request.content)
                            assert body['model'] == model
                            images = []
                            for data_url in body['extra_body']['image']:
                                header, encoded = data_url.split(',', 1)
                                assert header.startswith('data:image/') and header.endswith(';base64')
                                images.append(base64.b64decode(encoded, validate=True))
                        attempts.append({
                            'uploads': [fingerprint(image) for image in images],
                            'byte_identical': [sent == source for sent, source in zip(images, selected_bytes, strict=True)],
                            'body_bytes': len(request.content), 'body_file': capture.name,
                            'content_type': content_type, 'url': str(request.url),
                        })
                    except Exception as exc:
                        wire_errors.append(repr(exc))
                        raise
                    if retry_on_413 and len(attempts) == 1:
                        return httpx.Response(413, json={'error': {'code': 'payload_too_large'}})
                    # Accept any dimensions here so the baseline exposes the raw wire bytes and completes the real task.
                    return httpx.Response(200, json={'data': [{'b64_json': output}]})

                def inject_transport(provider=None, **kwargs):
                    return original_client(provider, **{**kwargs, 'transport': httpx.MockTransport(receive),
                                                        'trust_env': False, 'verify': False})

                revision = store.open_project(project_id)['canvas']['revision']
                canvas = store.apply_mutations(project_id, [
                    {'op': 'upsert_node', 'node': {'id': case, 'type': 'smart-image', 'x': 0, 'y': 0,
                                                  'images': [], 'pending': 1}},
                ], base_revision=revision)
                path = f'/api/project-library/{project_id}/image-generation-tasks'
                with patch.object(generation, '_create_image_transport_client', inject_transport):
                    response = await browser.post(path, json={
                        'prompt': f'Synthetic reference transport #619 {case}',
                        'routing_mode': 'manual', 'provider_id': provider_id, 'model': model,
                        'size': '1024x1024', 'result_node_id': case, 'base_revision': canvas['revision'],
                        'reference_asset_ids': selected_ids,
                    })
                    assert response.status_code == 202, response.text
                    task_id = response.json()['task_id']
                    if future := main.PROJECT_IMAGE_GENERATION_FUTURES.get(task_id):
                        await asyncio.wait_for(future, timeout=20)
                    status = await browser.get(f'{path}/{task_id}')
                assert not wire_errors, wire_errors
                assert status.status_code == 200, status.text
                task = status.json()
                assert task['status'] == 'succeeded', task
                assert len(attempts) == expected_attempts

                # Reopen durable project state rather than accepting the in-memory task projection.
                fresh = ProjectStore(store.root)
                try:
                    opened = fresh.open_project(project_id)['canvas']
                    history, = [row for row in opened['history'] if row['task_id'] == task_id]
                    assert history['id'] == task['result']['history_id']
                    assert history['actual_provider_id'] == provider_id and history['actual_model'] == model
                    assert history['request_payload']['reference_asset_ids'] == selected_ids
                    saved = [hashlib.sha256(Path(fresh.media_record(project_id, asset_id)['path']).read_bytes()).hexdigest()
                             for asset_id in asset_ids]
                finally:
                    fresh.close()
                result[case] = {'history': history, 'stored_sha256': saved,
                                'attempts': attempts, **attempts[-1]}
        return result

    try:
        with asyncio.Runner(loop_factory=NoIOLoop) as runner:
            result = runner.run(exercise())
        result_file.write_text(json.dumps(result, ensure_ascii=False), encoding='utf-8')
    finally:
        store.close()


if __name__ == '__main__':
    _run_offline(Path(sys.argv[1]))
