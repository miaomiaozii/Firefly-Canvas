"""#553: a paid provider result must retain an owner across a locked history sidecar."""
import base64
import ctypes
import functools
import io
import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager
from ctypes import wintypes
from http.server import BaseHTTPRequestHandler
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from PIL import Image

import main
from firefly_projects import ProjectStore

from tests.quiet_server import QuietThreadingHTTPServer

pytestmark = [
    pytest.mark.skipif(sys.platform != 'win32', reason='requires Win32 file-sharing semantics'),
    pytest.mark.slow,
]

PROVIDER_ID = 'paid-history-lock-stub'
UPSTREAM_ID = 'upstream-553'
ORIGIN = 'http://127.0.0.1'
NODE_ID = 'paid-result'
SEED = {'id': 'existing-history', 'status': 'succeeded', 'prompt': 'preserve me'}
TERMINAL = {'succeeded', 'failed', 'timeout', 'cancelled', 'download_failed', 'partial'}


@contextmanager
def _exclusive_history(path):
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
        if not close(handle):
            raise ctypes.WinError(ctypes.get_last_error())


def _hold_history(path, seconds, locked, log):
    # A status GET may wait for the writer; it must not extend the Win32 lock.
    with _exclusive_history(path):
        acquired = time.perf_counter()
        log('lock_acquired')
        with pytest.raises(PermissionError):
            path.read_bytes()
        locked.set()
        time.sleep(max(0, acquired + seconds - time.perf_counter()))
    log('lock_released', held_seconds=round(time.perf_counter() - acquired, 6))


def _retry_history_lock(monkeypatch, history, seconds, complete, read_status, log):
    import asyncio

    from app.services import project_history_settlement

    first_retry, budget_covered = threading.Event(), threading.Event()
    first_read, released = threading.Event(), threading.Event()
    requested_delay = 0.0

    async def advance_backoff(delay):
        nonlocal requested_delay
        requested_delay += delay
        if not first_retry.is_set():
            first_retry.set()
            assert await asyncio.to_thread(first_read.wait, 15), 'locked status read did not finish'
        elif requested_delay >= seconds:
            budget_covered.set()
            assert await asyncio.to_thread(released.wait, 15), 'Win32 lock was not released'
        else:
            await asyncio.sleep(0)

    started = time.perf_counter()
    with monkeypatch.context() as patch:
        # Advance only settlement backoff. Every retry still hits the locked file through the real Store.
        patch.setattr(project_history_settlement, 'asyncio', SimpleNamespace(
            get_running_loop=asyncio.get_running_loop, sleep=advance_backoff))
        try:
            with _exclusive_history(history):
                log('lock_acquired')
                with pytest.raises(PermissionError):
                    history.read_bytes()
                log('allow_provider_completion')
                complete.set()
                assert first_retry.wait(15), 'settlement did not retry under the Win32 lock'
                first = read_status()
                assert first['http'] == 200 and first['status'] not in TERMINAL, first
                first_read.set()
                assert budget_covered.wait(15), f'settlement stopped retrying after {requested_delay:g}s'
                last = read_status()
                assert last['http'] == 200 and last['status'] not in TERMINAL, last
            log('lock_released', held_seconds=round(time.perf_counter() - started, 6),
                requested_retry_seconds=round(requested_delay, 6))
        finally:
            first_read.set()
            released.set()


def _image_reply():
    output = io.BytesIO()
    Image.new('RGB', (5, 3), (38, 190, 133)).save(output, format='PNG')
    return {'data': [{'b64_json': base64.b64encode(output.getvalue()).decode()}]}


def _video_bytes():
    def box(tag, data):
        return (len(data) + 8).to_bytes(4, 'big') + tag + data

    return (box(b'ftyp', b'isom\x00\x00\x02\x00isomiso2avc1mp41')
            + box(b'moov', box(b'trak', box(b'mdia', box(b'hdlr', bytes(8) + b'vide' + bytes(4)))))
            + box(b'mdat', b'\x00'))


@contextmanager
def _provider(kind, log, *, image_url=False):
    delivering = threading.Event()
    complete = threading.Event()
    submit_path = f'/v1/{kind}s/generations'
    poll_path = f'{submit_path}/{UPSTREAM_ID}'

    class Handler(BaseHTTPRequestHandler):
        def _reply(self, body, content_type, status=200):
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _json(self, payload, status=200):
            self._reply(json.dumps(payload).encode(), 'application/json', status)

        def _deliver(self, payload):
            delivering.set()
            if not complete.wait(30):
                self._json({'error': 'test did not release the provider response'}, 500)
                return
            self._json(payload)
            log('provider_completed', path=self.path)

        def do_POST(self):
            log('provider_request', method='POST', path=self.path)
            self.rfile.read(int(self.headers['Content-Length']))
            if self.path != submit_path:
                self._json({'error': 'unexpected submit path'}, 400)
            elif kind == 'image':
                # Match the review's inline image response: no upstream task ID exists to re-query.
                self._deliver({'data': [{'url': f'{base_url}/result.png'}]} if image_url else _image_reply())
            else:
                self._json({'task_id': UPSTREAM_ID, 'status': 'queued'})

        def do_GET(self):
            log('provider_request', method='GET', path=self.path)
            if kind == 'video' and self.path == poll_path:
                self._deliver({'status': 'completed', 'videos': [f'{base_url}/result.mp4']})
            elif image_url and self.path == '/result.png':
                self._reply(base64.b64decode(_image_reply()['data'][0]['b64_json']), 'image/png')
            elif kind == 'video' and self.path == '/result.mp4':
                self._reply(_video_bytes(), 'video/mp4')
                log('provider_video_served', path=self.path)
            else:
                self._json({'error': 'unexpected poll path'}, 404)

        def log_message(self, *_args):
            pass

    with QuietThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        base_url = f'{ORIGIN}:{server.server_port}'
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield base_url, delivering, complete
        finally:
            complete.set()
            server.shutdown()
            thread.join()


def _response(response, expected=200):
    assert response.status_code == expected, (response.request.method, response.request.url.path,
                                              response.status_code, response.text)
    return response.json()


def _owned_state(client, url, directory, task_id):
    canvas = _response(client.get(url))['canvas']
    node = next(n for n in canvas['nodes'] if n['id'] == NODE_ID)
    history = json.loads((directory / 'history.json').read_bytes())['records']
    index_path = directory / 'media' / 'index.json'
    index = json.loads(index_path.read_bytes())['items'] if index_path.exists() else {}
    preview = client.get(f'{url}/cleanup-preview')

    def records(rows):
        return [{'status': r.get('status'), 'assets': [o['asset_id'] for o in r.get('outputs') or []]}
                for r in rows if r.get('task_id') == task_id]

    return {
        'node_assets': [item['asset_id'] for item in node.get('images') or []],
        'pending': len(node.get('pendingTasks') or []),
        'history_unavailable': bool(canvas.get('history_unavailable')),
        'history_api': records(canvas.get('history') or []),
        'history_disk': records(history),
        'seed_api': any(r.get('id') == SEED['id'] and r.get('prompt') == SEED['prompt']
                        for r in canvas.get('history') or []),
        'seed_disk': any(r.get('id') == SEED['id'] and r.get('prompt') == SEED['prompt'] for r in history),
        'media_index': sorted(index),
        'preview_http': preview.status_code,
        'candidates': ([(r['asset_id'], r.get('name') or r.get('filename'))
                        for r in preview.json()['preview']['candidates']]
                       if preview.status_code == 200 else preview.text),
    }


def _published(task, state):
    assets = state['node_assets']
    records = [{'status': 'succeeded', 'assets': assets}]
    return (task.get('status') == 'succeeded' and len(assets) == 1 and state['pending'] == 0
            and not state['history_unavailable'] and state['history_api'] == state['history_disk'] == records
            and state['seed_api'] and state['seed_disk'] and state['media_index'] == assets
            and state['preview_http'] == 200 and state['candidates'] == [])


def _task_status(client, path, log, phase, *, recover=False):
    response = client.get(path, params={'recover': int(recover)})
    data = response.json()
    state = {key: data.get(key) for key in ('status', 'error', 'can_recover')}
    state.update(http=response.status_code)
    if response.status_code != 200:
        state['error'] = data
    log(phase, **state)
    return state


@pytest.mark.parametrize('lock_seconds', [12, 60], ids=['12s', '60s'])
@pytest.mark.parametrize('kind', ['image', 'video'])
def test_paid_result_retains_owner_when_history_is_locked(request, tmp_path, monkeypatch, kind, lock_seconds):
    if lock_seconds == 60:
        failure = request.getfixturevalue('real_60s_history_locks')[kind]
        if failure is not None:
            raise failure
        return
    _check_paid_history_lock(tmp_path, monkeypatch, kind, lock_seconds, advance_backoff=True)


@pytest.fixture(scope='module')
def real_60s_history_locks(tmp_path_factory):
    # #691: each kind still holds its own real 60 s Win32 lock on its own project, provider and timeline;
    # the two windows overlap in one app lifetime instead of running back to back. Each nodeid raises only
    # its own kind's failure, so neither kind can pass on the other's window.
    with pytest.MonkeyPatch.context() as patch:
        return _run_paid_history_locks(tmp_path_factory.mktemp('paid-60s'), patch, ('image', 'video'), 60)


def test_result_url_survives_history_lock_past_generation_deadline(tmp_path, monkeypatch):
    from app.routers import api_project_library

    monkeypatch.setattr(api_project_library, 'image_generation_task_timeout_seconds', lambda: 4)
    _check_paid_history_lock(tmp_path, monkeypatch, 'image', 6, image_url=True)


def test_shutdown_cancels_executor_image_settlement_before_closing_store(tmp_path, monkeypatch):
    _check_paid_history_lock(tmp_path, monkeypatch, 'image', 8, shutdown=True)


def _check_paid_history_lock(tmp_path, monkeypatch, kind, lock_seconds, **options):
    _run_paid_history_locks(tmp_path, monkeypatch, (kind,), lock_seconds, **options)


def _scenario(kind, started, stubs, *, image_url=False):
    # One timeline, stub and provider id per kind: a concurrent kind's events never land in this timeline.
    timeline = []
    observations = {}

    def log(event, **fields):
        if event in {'locked_get', 'released_get', 'owners_after_release', 'flush_after_release'}:
            if fields == observations.get(event):
                return
            observations[event] = fields
        entry = dict(t=time.perf_counter() - started, event=event, **fields)
        timeline.append(entry)
        return entry

    base_url, delivering, complete = stubs.enter_context(_provider(kind, log, image_url=image_url))
    image = kind == 'image'
    size, width, height, ratio, resolution = ('1024x1024', 1024, 1024, '1:1', '1k') if image else (
        '1280x720', 1280, 720, '16:9', '720p')
    model = f'stub-{kind}'
    capabilities = {'sizes': [size], 'aspect_ratios': [ratio], 'resolutions': [resolution]}
    if not image:
        capabilities.update(min_duration=5, max_duration=5, qualities=['high'])
    provider = {'id': f'{PROVIDER_ID}-{kind}', 'name': 'Paid result stub', 'enabled': True, 'protocol': 'openai',
                'base_url': f'{base_url}/v1' if image else base_url,
                'image_request_mode': 'openai-json', f'{kind}_models': [model],
                f'{kind}_model_capabilities': {model: capabilities}}
    payload = {'prompt': 'Synthetic paid result', 'routing_mode': 'manual', 'provider_id': provider['id'],
               'model': model, 'media_type': kind, 'size': size, 'width': width, 'height': height,
               'aspect_ratio': ratio, 'resolution': resolution, 'n': 1, 'result_node_id': NODE_ID,
               'idempotency_key': f'paid-lock-553-{kind}'}
    if not image:
        payload.update(duration=5, quality='high')
    return SimpleNamespace(kind=kind, log=log, timeline=timeline, base_url=base_url, delivering=delivering,
                           complete=complete, provider=provider, payload=payload)


def _run_paid_history_locks(tmp_path, monkeypatch, kinds, lock_seconds, *, advance_backoff=False,
                            image_url=False, shutdown=False):
    """Returns {kind: failure or None}; a single scenario runs inline and raises directly."""
    # Retry, deadline and lifespan patches are app-wide, so they only run with one scenario in the app.
    assert len(kinds) == 1 or not (advance_backoff or image_url or shutdown)
    started = time.perf_counter()
    with ExitStack() as stubs, closing(ProjectStore(tmp_path / 'projects')) as store:
        scenarios = [_scenario(kind, started, stubs, image_url=image_url) for kind in kinds]
        if image_url:
            from app import core

            original = core.ensure_public_generation_target
            result_url = f'{scenarios[0].base_url}/result.png'

            async def allow_test_asset(url):
                if url == result_url:
                    return url, {}, {}
                return await original(url)

            monkeypatch.setattr(core, 'ensure_public_generation_target', allow_test_asset)
        monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', store)
        monkeypatch.setattr(main, 'provider_env_key_value', lambda _provider_id: 'offline-test-key')
        monkeypatch.setattr(main, 'load_api_providers', lambda: [scenario.provider for scenario in scenarios])
        with ExitStack() as lifespan:
            client = lifespan.enter_context(TestClient(main.app, base_url=ORIGIN, headers={'Origin': ORIGIN}))
            blocked_write = threading.Event()
            if shutdown:
                from firefly_projects import ProjectHistoryUnavailable

                complete_image = store.complete_image_generation

                def observe_locked_write(*args, **kwargs):
                    try:
                        return complete_image(*args, **kwargs)
                    except ProjectHistoryUnavailable:
                        blocked_write.set()
                        raise

                monkeypatch.setattr(store, 'complete_image_generation', observe_locked_write)
                monkeypatch.setattr(main, 'GLOBAL_LOOP', None)
            drive = functools.partial(_drive, client, store, monkeypatch, lifespan, blocked_write, lock_seconds,
                                      advance_backoff=advance_backoff, image_url=image_url, shutdown=shutdown)
            if len(scenarios) == 1:
                drive(scenarios[0])
                return {scenarios[0].kind: None}
            failures = {}

            def guarded(scenario):
                try:
                    drive(scenario)
                except BaseException as error:  # re-raised by this kind's own nodeid
                    failures[scenario.kind] = error
                else:
                    failures[scenario.kind] = None

            # One lifespan for both windows; the entered TestClient shares its portal across threads.
            with ThreadPoolExecutor(max_workers=len(scenarios), thread_name_prefix='paid-lock-553') as pool:
                list(pool.map(guarded, scenarios))
            return failures


def _drive(client, store, monkeypatch, lifespan, blocked_write, lock_seconds, scenario, *, advance_backoff,
           image_url, shutdown):
    kind, log, timeline = scenario.kind, scenario.log, scenario.timeline
    delivering, complete = scenario.delivering, scenario.complete
    image = kind == 'image'
    task_id = None
    try:
        project_id = _response(client.post('/api/project-library', json={'name': 'History lock'}))['project']['id']
        url = f'/api/project-library/{project_id}'
        saved = _response(client.patch(f'{url}/canvas', json={'base_revision': 0, 'mutations': [
            {'op': 'upsert_node', 'node': {'id': NODE_ID, 'type': 'smart-image', 'images': []}},
            {'op': 'set_canvas_meta', 'history': [SEED]},
        ]}))
        _response(client.post(f'{url}/flush'))
        directory = store.root / project_id
        history = directory / 'history.json'
        assert json.loads(history.read_bytes())['records'][0]['id'] == SEED['id']

        task_collection = f'{url}/{kind}-generation-tasks'
        response = client.post(task_collection, json={**scenario.payload, 'base_revision': saved['revision']})
        log('task_submit_response', http=response.status_code)
        task_id = _response(response, 202)['task_id']
        path = f'{task_collection}/{task_id}'
        assert delivering.wait(20), _task_status(client, path, log, 'provider_not_ready')

        if advance_backoff:
            _retry_history_lock(monkeypatch, history, lock_seconds, complete,
                                lambda: _task_status(client, path, log, 'locked_get'), log)
        else:
            # The 60s, deadline and shutdown cases must survive real elapsed time.
            locked = threading.Event()
            with ThreadPoolExecutor(max_workers=1) as executor:
                hold = executor.submit(_hold_history, history, lock_seconds, locked, log)
                if not locked.wait(5):
                    hold.result(timeout=1)
                    pytest.fail('Win32 holder exited without acquiring the history lock')
                log('allow_provider_completion')
                complete.set()
                if shutdown:
                    assert blocked_write.wait(5), 'executor worker never reached blocked settlement'
                    lifespan.close()
                    assert not hold.done(), 'lifespan waited for the filesystem lock to release'
                    assert len([e for e in timeline if e.get('method') == 'POST']) == 1
                    return
                while not hold.done():
                    task = _task_status(client, path, log, 'locked_get')
                    if task['status'] in TERMINAL:
                        break
                    time.sleep(0.25)
                hold.result()

        deadline = time.monotonic() + 12
        recovered = False
        while True:
            flushed = client.post(f'{url}/flush')
            log('flush_after_release', http=flushed.status_code)
            task = _task_status(client, path, log, 'released_get')
            state = _owned_state(client, url, directory, task_id)
            log('owners_after_release', **state)
            if _published(task, state) or time.monotonic() >= deadline:
                break
            if not recovered and task['status'] in {'failed', 'timeout', 'download_failed'}:
                recovered = True
                _task_status(client, path, log, 'recover_once', recover=True)
            elif recovered and task['status'] in {'failed', 'timeout', 'download_failed'} and not task['can_recover']:
                break
            time.sleep(0.25)

        posts = [e for e in timeline if e.get('method') == 'POST']
        locked = next(e['t'] for e in timeline if e['event'] == 'lock_acquired')
        released = next(e['t'] for e in timeline if e['event'] == 'lock_released')
        assert len(posts) == 1, posts
        assert any(locked <= e['t'] <= released and e['event'] == 'provider_completed' for e in timeline)
        if not image:
            assert any(locked <= e['t'] <= released and e['event'] == 'provider_video_served' for e in timeline)
        if image_url:
            assert [e['path'] for e in timeline if e.get('method') == 'GET'] == ['/result.png']
        log('final_state', task=task, **state)
        assert _published(task, state), {'task': task, **state}
    finally:
        print('PAID_HISTORY_LOCK ' + json.dumps({'kind': kind, 'hold': lock_seconds,
              'task_id': task_id, 'timeline': sorted(timeline, key=lambda e: e['t'])}, ensure_ascii=False), flush=True)
        if task_id:
            with main.CANVAS_TASK_LOCK:
                main.CANVAS_TASKS.pop(task_id, None)
