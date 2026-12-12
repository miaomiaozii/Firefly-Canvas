"""Opaque provider IDs must select the same GET target before and after restart (#544)."""
import asyncio
import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler

import httpx
import pytest

import main
from app.services import generation
from firefly_projects import ProjectStore
from tests.quiet_server import QuietThreadingHTTPServer
from tests.test_project_video_generation import small_structural_mp4


MODEL = 'stub-video-return-544'
ASSET = '/finish.mp4'


@pytest.mark.parametrize('protocol,root,submit,polls,provider_id,receipt_kind', [
    ('openai', '', '/v1/videos/generations', ['/v1/videos/generations/YWJjZA%3D%3D'], 'YWJjZA==', 'binding'),
    ('openai', '', '/v1/videos/generations', ['/v1/videos/generations/a%2Bb'], 'a+b', 'binding'),
    ('openai', '', '/v1/videos/generations', ['/v1/videos/generations/task%401'], 'task@1', 'legacy-url'),
    ('openai', '', '/v1/videos/generations', ['/v1/videos/generations/%E4%BB%BB%20%E5%8A%A1%3F%23%25'], '任 务?#%', 'binding'),
    ('openai', '', '/v1/videos/generations', ['/v1/videos/generations/part%2Fchild'], 'part/child', 'legacy-binding'),
    ('openai', '', '/v1/videos/generations', ['/v1/videos/generations/task%3A1'], 'task:1', 'legacy-binding'),
    ('apimart', '', '/v1/videos/generations', ['/v1/tasks/part%2Fchild?language=zh'], 'part/child', 'binding'),
    ('volcengine', '', '/api/v3/contents/generations/tasks', ['/api/v3/contents/generations/tasks/part%2Fchild'], 'part/child', 'binding'),
    ('openai', '/yuli.host', '/v1/video/create', ['/v1/videos/part%2Fchild', '/v1/video/query?id=part%2Fchild'], 'part/child', 'binding'),
], ids=['openai-padding', 'openai-plus', 'openai-at-legacy-url', 'openai-unicode-delimiters', 'openai-slash-legacy-binding',
        'openai-colon-legacy-binding', 'apimart-slash', 'volcengine-slash', 'yuli-slash-query'])
def test_realtime_and_restart_use_the_same_encoded_target(
    monkeypatch, tmp_path, protocol, root, submit, polls, provider_id, receipt_kind,
):
    calls = []
    polling = threading.Event()
    release = threading.Event()
    submit = root + submit
    polls = [root + path for path in polls]

    class Handler(BaseHTTPRequestHandler):
        def reply(self, status, body, mime='application/json'):
            data = json.dumps(body).encode() if mime == 'application/json' else body
            self.send_response(status)
            self.send_header('Content-Type', mime)
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass  # The original request is disconnected to simulate a restart.

        def do_POST(self):
            self.rfile.read(int(self.headers['Content-Length']))
            calls.append(('POST', self.path))
            self.reply(200, {'task_id': provider_id, 'status': 'processing'})

        def do_GET(self):
            calls.append(('GET', self.path))
            if self.path == ASSET:
                self.reply(200, small_structural_mp4(), 'video/mp4')
            elif self.path == polls[-1] or self.path not in polls:
                if not polling.is_set():
                    polling.set()
                    release.wait(15)
                self.reply(200, {'status': 'succeeded', 'video_url': base + ASSET})
            else:
                self.reply(404, {'error': 'use query fallback'})

        def log_message(self, *_args):
            pass

    async def scenario():
        store = ProjectStore(tmp_path / 'projects', snapshot_delay=0)
        monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', store)
        monkeypatch.setattr(main, 'GLOBAL_LOOP', asyncio.get_running_loop())
        monkeypatch.setattr(main, 'provider_env_key_value', lambda _id: 'return-key-544')
        provider = {'id': 'return-544', 'name': 'Return local stub', 'enabled': True,
                    'protocol': protocol, 'base_url': base + root, 'video_models': [MODEL],
                    'video_model_capabilities': {MODEL: {'sizes': ['1280x720'], 'aspect_ratios': ['16:9'],
                        'resolutions': ['720p'], 'min_duration': 5, 'max_duration': 5}}}
        monkeypatch.setattr(main, 'load_api_providers', lambda: [provider])
        guard = generation.ensure_public_generation_target

        async def guard_stub(url, label):
            if url == base + ASSET:
                return url, {}, {}
            return await guard(url, label)

        monkeypatch.setattr(generation, 'ensure_public_generation_target', guard_stub)
        project_id = store.create_project('video poll path #544')['id']
        store.apply_mutations(project_id, [{'op': 'upsert_node', 'node': {'id': 'video', 'type': 'smart-image'}}], base_revision=0)
        url = f'/api/project-library/{project_id}'
        task_id = None
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://127.0.0.1',
                                     headers={'origin': 'http://127.0.0.1'}) as client:
            try:
                response = await client.post(url + '/video-generation-tasks', json={
                    'prompt': 'return probe video', 'routing_mode': 'manual', 'provider_id': provider['id'],
                    'model': MODEL, 'duration': 5, 'size': '', 'resolution': '',
                    'result_node_id': 'video', 'base_revision': 1,
                })
                assert response.status_code == 202, response.text
                task_id = response.json()['task_id']
                worker = main.PROJECT_VIDEO_GENERATION_FUTURES[task_id]
                try:
                    assert await asyncio.to_thread(polling.wait, 10), calls
                    before = (await client.get(url)).json()['canvas']
                    receipt = before['nodes'][0]['pendingTasks'][0]['provider_task']
                    assert receipt['task_id'] == provider_id and receipt['binding'], receipt
                    if receipt_kind == 'legacy-url':
                        receipt = {key: value for key, value in receipt.items() if key != 'binding'}
                        receipt['task_url'] = base + submit
                    elif receipt_kind == 'legacy-binding':
                        old_polls = [base + path for path in [f'{submit}/{provider_id}',
                                     f'/v1/tasks/{provider_id}', f'/v2/videos/generations/{provider_id}']]
                        old_target = [provider['id'], protocol, MODEL, base + submit, old_polls]
                        receipt['binding'] = hashlib.sha256(json.dumps(old_target, separators=(',', ':')).encode()).hexdigest()
                    if receipt_kind != 'binding':
                        store.attach_media_generation_provider_task(project_id, task_id, receipt)
                finally:
                    worker.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await worker
                    release.set()
                store.flush(project_id)
                store.close()
                with main.CANVAS_TASK_LOCK:
                    main.CANVAS_TASKS.pop(task_id)
                store = ProjectStore(store.root, snapshot_delay=0)
                monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', store)
                task_url = url + '/video-generation-tasks/' + task_id
                deadline = asyncio.get_running_loop().time() + 10
                while True:
                    response = await client.get(task_url)
                    assert response.status_code == 200, response.text
                    result = response.json()
                    if result['status'] in {'succeeded', 'failed'}:
                        break
                    assert asyncio.get_running_loop().time() < deadline, result
                    await asyncio.sleep(0.03)
                print(f'{protocol}{root} {provider_id!r} {receipt_kind}: terminal={result["status"]} provider={calls}')
                assert [method for method, _ in calls].count('POST') == 1, calls
                assert result['status'] == 'succeeded', result
                assert calls == [('POST', submit), *[('GET', path) for path in polls * 2], ('GET', ASSET)]
                video, = result['result']['video_items']
                downloaded = await client.get(video['url'])
                assert downloaded.status_code == 200 and downloaded.content == small_structural_mp4()
                canvas = (await client.get(url)).json()['canvas']
                assert not canvas['nodes'][0].get('pendingTasks'), canvas
            finally:
                store.close()
                with main.CANVAS_TASK_LOCK:
                    main.CANVAS_TASKS.pop(task_id, None)

    with QuietThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        base = f'http://127.0.0.1:{server.server_port}'
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            asyncio.run(scenario())
        finally:
            release.set()
            server.shutdown()
            thread.join(timeout=2)
