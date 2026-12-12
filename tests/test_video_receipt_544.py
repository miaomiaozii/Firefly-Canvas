import asyncio
import copy
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler

import httpx
import pytest

import main
from app.services import generation
from firefly_projects import ProjectStore

from tests.quiet_server import QuietThreadingHTTPServer


MODEL = 'veo3-receipt-test'
PROVIDER_ID = 'receipt-544'
SUBMIT = '/v2/videos/generations'
FALLBACK = '/v1/videos/generations'
TASK_ID = 'paid-provider-task-544'
POLL = f'{SUBMIT}/{TASK_ID}'
ASSET = '/finished.mp4'


def _box(kind, payload):
    return (len(payload) + 8).to_bytes(4, 'big') + kind + payload


VIDEO = (_box(b'ftyp', b'isom\x00\x00\x02\x00isomiso2avc1mp41')
         + _box(b'moov', _box(b'trak', _box(b'mdia', _box(b'hdlr', b'\0' * 8 + b'vide' + b'\0' * 4))))
         + _box(b'mdat', b'\0'))


@pytest.fixture
def video_stub(request):
    mode = getattr(request, 'param', '')
    accepted_submit = FALLBACK if mode == 'fallback' else SUBMIT
    accepted_poll = f'{accepted_submit}/{TASK_ID}'

    class Handler(BaseHTTPRequestHandler):
        def respond(self, status, payload, mime='application/json', location=None):
            body = json.dumps(payload).encode() if mime == 'application/json' else payload
            self.send_response(status)
            if location:
                self.send_header('Location', location)
            self.send_header('Content-Type', mime)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass  # A simulated restart closes the original polling connection.

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            calls.append(('POST', self.path, body['model']))
            if self.path == accepted_submit:
                self.respond(200, {'task_id': TASK_ID, 'status': 'processing'})
            else:
                self.respond(404, {'error': 'unavailable submit endpoint'})

        def do_GET(self):
            calls.append(('GET', self.path, self.headers.get('Authorization')))
            if self.path == accepted_poll:
                if not polling.is_set():
                    polling.set()
                    release.wait(15)
                elif mode == 'manual-cancel' and sum(call[:2] == ('GET', accepted_poll) for call in calls) == 2:
                    release.wait(15)
                elif mode == 'redirect':
                    self.respond(302, {}, location=base + '/unconfigured-task')
                    return
                elif mode == 'manual-failed':
                    self.respond(200, {'status': 'failed', 'message': 'original task refused'})
                    return
                elif mode.startswith('poll-diagnostic-'):
                    failure = mode.removeprefix('poll-diagnostic-')
                    if failure == 'reset':
                        self.connection.shutdown(socket.SHUT_RDWR)
                        self.close_connection = True
                    elif failure == 'html':
                        self.respond(200, b'<html>test-key</html>', 'text/html')
                    else:
                        self.respond(int(failure), {'message': 'Bearer test-key'})
                    return
                self.respond(200, {'status': 'succeeded', 'video_url': base + ASSET})
            elif self.path == ASSET:
                self.respond(200, VIDEO, 'video/mp4')
            else:
                self.respond(404, {'error': 'unexpected poll'})

        def log_message(self, *_args):
            pass

    calls = []
    polling = threading.Event()
    release = threading.Event()
    with QuietThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        base = f'http://127.0.0.1:{server.server_port}'
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield base, calls, polling, release, mode
        finally:
            release.set()
            server.shutdown()
            thread.join(timeout=2)


@pytest.fixture
def project_env(tmp_path, monkeypatch, video_stub):
    base, *_ = video_stub
    config = tmp_path / 'providers.json'
    provider = {
        'id': PROVIDER_ID, 'name': 'Video receipt local stub', 'enabled': True,
        'protocol': 'openai', 'base_url': base, 'video_models': [MODEL],
        'video_model_capabilities': {MODEL: {
            'sizes': ['1280x720'], 'aspect_ratios': ['16:9'], 'resolutions': ['720p'],
            'min_duration': 5, 'max_duration': 5,
        }},
    }
    config.write_text(json.dumps([provider]), encoding='utf-8')
    monkeypatch.setattr(main, 'API_PROVIDERS_FILE', str(config))
    monkeypatch.setattr(main, 'provider_env_key_value', lambda provider_id: 'test-key' if provider_id == PROVIDER_ID else '')
    output = tmp_path / 'output'
    output.mkdir()
    monkeypatch.setattr(main, 'OUTPUT_OUTPUT_DIR', str(output))
    store = ProjectStore(tmp_path / 'projects', snapshot_delay=0)
    monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', store)
    project_id = store.create_project('receipt #544')['id']
    store.apply_mutations(project_id, [
        {'op': 'upsert_node', 'node': {'id': 'video', 'type': 'smart-image', 'x': 0}},
        {'op': 'upsert_node', 'node': {'id': 'edited', 'type': 'prompt', 'x': 0}},
    ], base_revision=0)
    try:
        yield store, project_id, config, provider
    finally:
        store.close()
        with main.CANVAS_TASK_LOCK:
            for key, entry in list(main.CANVAS_TASKS.items()):
                if entry.get('project_id') == project_id:
                    main.CANVAS_TASKS.pop(key)


def _client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://127.0.0.1',
                             headers={'origin': 'http://127.0.0.1'})


async def _submit(client, project_url, monkeypatch):
    monkeypatch.setattr(main, 'GLOBAL_LOOP', asyncio.get_running_loop())
    response = await client.post(project_url + '/video-generation-tasks', json={
        'prompt': 'find the original video task', 'routing_mode': 'manual', 'provider_id': PROVIDER_ID,
        'model': MODEL, 'duration': 5, 'result_node_id': 'video', 'base_revision': 1,
    })
    assert response.status_code == 202, response.text
    task_id = response.json()['task_id']
    return project_url + '/video-generation-tasks/' + task_id, task_id, main.PROJECT_VIDEO_GENERATION_FUTURES[task_id]


async def _canvas(client, project_url):
    response = await client.get(project_url)
    assert response.status_code == 200, response.text
    return response.json()['canvas']


async def _patch(client, project_url, revision, *nodes):
    return await client.patch(project_url + '/canvas', json={
        'base_revision': revision, 'client_id': 'receipt-544',
        'mutations': [{'op': 'upsert_node', 'node': node} for node in nodes],
    })


def _receipt_video_node_544(canvas, node_id):
    return next(node for node in canvas['nodes'] if node['id'] == node_id)


def test_live_video_receipt_round_trips_with_unrelated_edit(project_env, video_stub, monkeypatch):
    async def scenario():
        store, project_id, *_ = project_env
        base, calls, polling, release, _ = video_stub
        url = f'/api/project-library/{project_id}'
        async with _client() as client:
            _, _, worker = await _submit(client, url, monkeypatch)
            try:
                assert await asyncio.to_thread(polling.wait, 10), calls
                canvas = await _canvas(client, url)
                video = _receipt_video_node_544(canvas, 'video')
                receipt = video['pendingTasks'][0]['provider_task']
                edited = {**_receipt_video_node_544(canvas, 'edited'), 'x': 27}
                echo = await _patch(client, url, canvas['revision'], video, edited)
                print(f'live task_url={receipt.get("task_url")} echo={echo.status_code} provider={calls}')
                if 'task_url' in receipt:
                    assert receipt['task_url'] == base + SUBMIT
                    print(f'echo detail: {echo.json().get("detail")}')
                    del video['pendingTasks'][0]['provider_task']['task_url']
                    control = await _patch(client, url, canvas['revision'], video, edited)
                    print(f'same patch minus task_url={control.status_code}')
                assert echo.status_code == 200, echo.text
                assert 'task_url' not in receipt, receipt
                store.flush(project_id)
                disk = json.loads((store.root / project_id / 'canvas.json').read_text(encoding='utf-8'))
                assert 'task_url' not in _receipt_video_node_544(disk, 'video')['pendingTasks'][0]['provider_task']
                assert _receipt_video_node_544(disk, 'edited')['x'] == 27
            finally:
                release.set()
                await asyncio.wait_for(worker, 10)
        assert [(method, path) for method, path, _ in calls] == [('POST', SUBMIT), ('GET', POLL), ('GET', ASSET)]
        print(f'live complete provider={calls}')

    asyncio.run(scenario())


def _forget_runtime(task_id):
    with main.CANVAS_TASK_LOCK:
        main.CANVAS_TASKS.pop(task_id, None)
        assert task_id not in main.PROJECT_VIDEO_GENERATION_FUTURES


def _reopen_store(store, project_id, task_id, monkeypatch):
    store.flush(project_id)
    store.close()
    _forget_runtime(task_id)
    reopened = ProjectStore(store.root, snapshot_delay=0)
    monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', reopened)
    return reopened


async def _task_result(client, task_url):
    deadline = asyncio.get_running_loop().time() + 10
    while asyncio.get_running_loop().time() < deadline:
        response = await client.get(task_url)
        assert response.status_code == 200, response.text
        status = response.json()
        if status['status'] in {'succeeded', 'failed'}:
            return status
        await asyncio.sleep(0.03)
    pytest.fail(f'restart did not reach a terminal state: {status}')


@pytest.mark.parametrize(('video_stub', 'receipt_kind'), [
    ('normal', 'new'), ('fallback', 'new'), ('normal', 'legacy'),
    ('normal', 'legacy-unconfigured'), ('normal', 'config-drift'), ('redirect', 'new'),
    ('normal', 'missing-provider'), ('normal', 'missing-key'), ('manual-failed', 'config-drift'),
], ids=['new-v2', 'new-v1-fallback', 'legacy', 'legacy-unconfigured', 'config-drift', 'redirect-blocked',
        'missing-provider', 'missing-key', 'manual-provider-failed'],
    indirect=['video_stub'])
def test_video_receipt_restart_repolls_only_the_original_configured_task(
    project_env, video_stub, receipt_kind, monkeypatch,
):
    async def scenario():
        store, project_id, config, provider = project_env
        base, calls, polling, release, variant = video_stub
        url = f'/api/project-library/{project_id}'
        accepted = FALLBACK if variant == 'fallback' else SUBMIT
        task_poll = f'{accepted}/{TASK_ID}'
        recoverable = receipt_kind in {'config-drift', 'missing-provider', 'missing-key'}
        pending_failure = recoverable or receipt_kind == 'legacy-unconfigured'
        will_fail = pending_failure or variant == 'redirect'
        submission_calls = [('POST', SUBMIT, MODEL)]
        if variant == 'fallback':
            submission_calls.append(('POST', FALLBACK, MODEL))
        original_poll = ('GET', task_poll, 'Bearer test-key')
        asset_guard = generation.ensure_public_generation_target

        async def allow_only_stub_asset(locator, label):
            if locator == base + ASSET:
                return locator, {}, {}
            return await asset_guard(locator, label)

        # The test allows its one loopback asset; HTTP streaming, validation and archive are real.
        monkeypatch.setattr(generation, 'ensure_public_generation_target', allow_only_stub_asset)
        async with _client() as client:
            task_url, task_id, worker = await _submit(client, url, monkeypatch)
            try:
                assert await asyncio.to_thread(polling.wait, 10), calls
                assert calls == submission_calls + [original_poll]
                before = await _canvas(client, url)
                receipt = _receipt_video_node_544(before, 'video')['pendingTasks'][0]['provider_task']
                assert receipt['task_id'] == TASK_ID
                assert receipt['provider_id'] == PROVIDER_ID
                assert receipt['model'] == MODEL
                assert 'task_url' not in receipt
                assert receipt['binding']
                if receipt_kind.startswith('legacy'):
                    receipt = {k: v for k, v in receipt.items() if k != 'binding'}
                    receipt['task_url'] = base + (accepted if receipt_kind == 'legacy' else '/unconfigured' + accepted)
                    store.attach_media_generation_provider_task(project_id, task_id, receipt)
            finally:
                worker.cancel()
                try:
                    await worker
                except asyncio.CancelledError:
                    pass
                finally:
                    release.set()
            assert worker.cancelled()
            reopened = _reopen_store(store, project_id, task_id, monkeypatch)
            try:
                canvas = await _canvas(client, url)
                video = _receipt_video_node_544(canvas, 'video')
                original_pending = copy.deepcopy(video['pendingTasks'])
                assert original_pending[0]['provider_task'] == receipt

                if receipt_kind == 'legacy':
                    edited = {**_receipt_video_node_544(canvas, 'edited'), 'x': 52}
                    echo = await _patch(client, url, canvas['revision'], video, edited)
                    assert echo.status_code == 200, echo.text
                    canvas = await _canvas(client, url)
                    video = _receipt_video_node_544(canvas, 'video')
                    assert _receipt_video_node_544(canvas, 'edited')['x'] == 52
                    assert video['pendingTasks'] == original_pending

                    edited_with_url = {**edited, 'images': [{'asset_id': 'not-an-asset', 'url': base + ASSET}]}
                    external = await _patch(client, url, canvas['revision'], video, edited_with_url)
                    assert external.status_code == 400, external.text
                    assert '项目节点只能引用项目媒体资源 ID' in external.text

                    nested_url = copy.deepcopy(video)
                    nested_url['pendingTasks'][0]['provider_task']['other_url'] = base + ASSET
                    other_field = await _patch(client, url, canvas['revision'], nested_url)
                    assert other_field.status_code == 400, other_field.text

                    forged = copy.deepcopy(original_pending[0])
                    forged['taskId'] = 'forged-project-task'
                    forged['provider_task']['task_id'] = 'forged-upstream-task'
                    forged['provider_task']['task_url'] = base + '/not-an-upstream-route'
                    generic_forgery = copy.deepcopy(forged)
                    generic_forgery['provider_task'].pop('task_url')
                    saved = await _patch(client, url, canvas['revision'], {**video, 'pendingTasks': [forged]},
                                         {**edited, 'pendingTasks': [generic_forgery]})
                    assert saved.status_code == 200, saved.text
                    canvas = await _canvas(client, url)
                    assert _receipt_video_node_544(canvas, 'video')['pendingTasks'] == original_pending
                    assert not _receipt_video_node_544(canvas, 'edited').get('pendingTasks')
                    forged_status = await client.get(url + '/video-generation-tasks/forged-project-task')
                    assert forged_status.status_code == 404, forged_status.text

                if receipt_kind == 'config-drift':
                    changed = {**provider, 'video_generation_endpoint': '/changed/submit'}
                    config.write_text(json.dumps([changed]), encoding='utf-8')
                elif receipt_kind == 'missing-provider':
                    config.write_text('[]', encoding='utf-8')
                elif receipt_kind == 'missing-key':
                    monkeypatch.setattr(main, 'provider_env_key_value', lambda _provider_id: '')

                first = await client.get(task_url)
                assert first.status_code == 200, first.text
                assert first.json()['resuming']
                result = await _task_result(client, task_url)
                assert result['status'] == ('failed' if will_fail else 'succeeded'), result
                if will_fail:
                    assert TASK_ID in result['error']
                    if pending_failure:
                        assert result['submission_unknown'] is True
                        assert result['code'] == 'video_submission_unknown'
                        assert result['can_recover'] is True
                        assert '可能已扣费' in result['error']
                        assert calls == submission_calls + [original_poll]
                    assert reopened.list_media(project_id) == []
                else:
                    item, = result['result']['video_items']
                    asset = await client.get(item['url'])
                    assert asset.status_code == 200, asset.text
                    assert asset.headers['content-type'] == 'video/mp4'
                    assert asset.content == VIDEO

                final_store = _reopen_store(reopened, project_id, task_id, monkeypatch)
                try:
                    saved = await _task_result(client, task_url)
                    assert saved['status'] == result['status']
                    assert not saved.get('resuming')
                    history = saved['result']['history_record']
                    assert history['actual_provider_id'] == PROVIDER_ID
                    assert history['actual_model'] == MODEL
                    assert not _receipt_video_node_544(await _canvas(client, url), 'video').get('pendingTasks')
                    if will_fail:
                        assert TASK_ID in history['error']
                        assert not history['outputs']
                        if pending_failure:
                            assert saved['submission_unknown'] is True
                            assert saved['can_recover'] is True
                            assert 'video_poll' not in history
                        if recoverable:
                            config.write_text(json.dumps([provider]), encoding='utf-8')
                            monkeypatch.setattr(main, 'provider_env_key_value', lambda key: 'test-key' if key == PROVIDER_ID else '')
                            unchanged = await client.get(task_url)
                            assert unchanged.json()['submission_unknown'] is True
                            blocked = await client.post(url + '/video-generation-tasks', json={
                                'prompt': 'retry requires consent', 'result_node_id': 'video', 'duration': 5,
                                'base_revision': (await _canvas(client, url))['revision'],
                            })
                            assert blocked.status_code == 409, blocked.text
                            assert blocked.json()['detail']['code'] == 'video_submission_unknown'
                            assert calls == submission_calls + [original_poll]
                            queried = await client.get(task_url, params={'recover': '1'})
                            assert queried.status_code == 200, queried.text
                            recovered = await _task_result(client, task_url)
                            outcome = 'failed' if variant == 'manual-failed' else 'succeeded'
                            assert recovered['status'] == outcome, recovered
                            assert not recovered.get('submission_unknown') and not recovered.get('can_recover')
                            if outcome == 'succeeded':
                                output, = recovered['result']['video_items']
                                assert (await client.get(output['url'])).content == VIDEO
                            reopened_again = _reopen_store(final_store, project_id, task_id, monkeypatch)
                            try:
                                repeated = await client.get(task_url, params={'recover': '1'})
                                assert repeated.json()['status'] == outcome, repeated.text
                                current = await _canvas(client, url)
                                entries = [record for record in current['history'] if record['task_id'] == task_id]
                                assert len(entries) == 1 and 'video_poll' not in entries[0]
                            finally:
                                reopened_again.close()
                    else:
                        output, = history['outputs']
                        assert output['asset_id'] == item['asset_id']
                        assert history['route_reason'] == 'restart-resume'
                        assert (await client.get(item['url'])).content == VIDEO
                finally:
                    final_store.close()
            finally:
                reopened.close()

        expected = submission_calls + [original_poll]
        if variant == 'redirect':
            expected += [original_poll, ('GET', f'{FALLBACK}/{TASK_ID}', 'Bearer test-key'),
                         ('GET', f'/v1/tasks/{TASK_ID}', 'Bearer test-key')]
        elif variant == 'manual-failed':
            expected += [original_poll]
        elif not will_fail or recoverable:
            expected += [original_poll, ('GET', ASSET, None)]
        print(f'restart {variant}/{receipt_kind} status={result["status"]} provider={calls}'
              + (f' error={result["error"]}' if will_fail else ''))
        assert calls == expected

    asyncio.run(scenario())


@pytest.mark.parametrize('video_stub', ['manual-cancel'], indirect=True)
def test_cancel_manual_video_poll_preserves_receipt_and_can_query_again(project_env, video_stub, monkeypatch):
    async def scenario():
        store, project_id, config, provider = project_env
        base, calls, polling, release, _ = video_stub
        project_url = f'/api/project-library/{project_id}'
        poll = ('GET', POLL, 'Bearer test-key')
        accept = [('POST', SUBMIT, MODEL), poll]
        asset_guard = generation.ensure_public_generation_target

        async def allow_stub_video(locator, label):
            if locator == base + ASSET:
                return locator, {}, {}
            return await asset_guard(locator, label)

        monkeypatch.setattr(generation, 'ensure_public_generation_target', allow_stub_video)
        async with _client() as client:
            task_url, task_id, worker = await _submit(client, project_url, monkeypatch)
            try:
                assert await asyncio.to_thread(polling.wait, 10), calls
            finally:
                worker.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await worker
                release.set()
            reopened = _reopen_store(store, project_id, task_id, monkeypatch)
            try:
                config.write_text('[]', encoding='utf-8')
                await client.get(task_url)
                unknown = await _task_result(client, task_url)
                assert unknown['submission_unknown'] is True and unknown['can_recover'] is True
                assert calls == accept
                before = reopened.open_project(project_id)['canvas']
                record, = [r for r in before['history'] if r['task_id'] == task_id]
                assert record['video_poll']['provider_task']['task_id'] == TASK_ID
                config.write_text(json.dumps([provider]), encoding='utf-8')
                release.clear()
                request = await client.get(task_url, params={'recover': 1})
                assert request.json()['status'] == 'running', request.text
                try:
                    async with asyncio.timeout(8):
                        while calls == accept:
                            await asyncio.sleep(0.01)
                    assert calls == accept + [poll]
                    transport = httpx.ASGITransport(app=main.app, raise_app_exceptions=False)
                    async with httpx.AsyncClient(transport=transport, base_url=str(client.base_url), headers=client.headers) as browser:
                        cancelled = await browser.post(task_url + '/cancel')
                    assert cancelled.status_code == 200, cancelled.text
                    assert cancelled.json()['status'] == 'failed'
                    current = (await client.get(task_url)).json()
                    assert current['status'] == 'failed' and not current.get('resuming')
                    assert current['submission_unknown'] is True and current['can_recover'] is True
                    assert not current.get('cancel_requested') and not current.get('cancelled_by_user')
                    assert reopened.open_project(project_id)['canvas'] == before
                finally:
                    release.set()
                assert (await client.get(task_url, params={'recover': 1})).json()['status'] == 'running'
                final = await _task_result(client, task_url)
                assert final['status'] == 'succeeded', final
                item, = final['result']['video_items']
                assert (await client.get(item['url'])).content == VIDEO
                after = reopened.open_project(project_id)['canvas']
                saved, = [r for r in after['history'] if r['task_id'] == task_id]
                assert saved['id'] == record['id'] and 'video_poll' not in saved
                assert calls == accept + [poll, poll, ('GET', ASSET, None)]
            finally:
                reopened.close()

    asyncio.run(scenario())


def test_cancel_live_video_without_complete_request_snapshot(project_env, video_stub, monkeypatch):
    async def scenario():
        store, project_id, *_ = project_env
        _, calls, polling, release, _ = video_stub
        async with _client() as client:
            task_url, task_id, worker = await _submit(client, f'/api/project-library/{project_id}', monkeypatch)
            try:
                assert await asyncio.to_thread(polling.wait, 10), calls
                # Model a legacy runtime entry; this does not alter the persisted task or provider reply.
                with main.CANVAS_TASK_LOCK:
                    main.CANVAS_TASKS[task_id].pop('request_payload')
                transport = httpx.ASGITransport(app=main.app, raise_app_exceptions=False)
                async with httpx.AsyncClient(transport=transport, base_url=str(client.base_url), headers=client.headers) as browser:
                    cancelled = await browser.post(task_url + '/cancel')
                assert cancelled.status_code == 200, cancelled.text
                stopped = cancelled.json()
                assert stopped['status'] == 'failed' and stopped['submission_unknown'] is True
                assert stopped['can_recover'] is True
                assert stopped['error'] == '仅停止本地取回，服务商可能已扣费'
                ordinary = (await client.get(task_url)).json()
                assert ordinary['status'] == 'failed' and ordinary['can_recover'] is True
                assert not ordinary.get('cancel_requested')
                canvas = store.open_project(project_id)['canvas']
                saved, = [r for r in canvas['history'] if r['task_id'] == task_id]
                assert saved['status'] == 'failed' and saved['result_node_id'] == 'video'
                assert saved['video_poll']['provider_task']['task_id'] == TASK_ID
                assert saved['video_poll']['request_payload']['prompt']
                assert not _receipt_video_node_544(canvas, 'video').get('pendingTasks')
                assert calls == [('POST', SUBMIT, MODEL), ('GET', POLL, 'Bearer test-key')]
            finally:
                release.set()
                worker.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await worker

    asyncio.run(scenario())
