import asyncio
import atexit
import functools
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest

from tests.quiet_server import QuietThreadingHTTPServer


MODEL = 'veo3-sibling-test'
PROVIDER = 'video-siblings-579'
SUBMIT = '/v2/videos/generations'
NODE_ID = 'video'
# #691: assertions cover request order, durable receipts and assets, never elapsed time. The stub parks on
# the cut GET and siblings poll one after another, so a shorter interval adds no extra poll rounds.
FAST_POLL_579 = 0.05


def _job(index):
    return f'job-{index}'


def _poll(index):
    return f'{SUBMIT}/{_job(index)}'


def _video_asset_path_579(index):
    return f'/finished-{index}.mp4'


def _video(index):
    def box(kind, payload):
        return (len(payload) + 8).to_bytes(4, 'big') + kind + payload

    return (
        box(b'ftyp', b'isom\x00\x00\x02\x00isomiso2avc1mp41')
        + box(b'moov', box(b'trak', box(b'mdia', box(b'hdlr', b'\0' * 8 + b'vide' + b'\0' * 4))))
        + box(b'mdat', bytes([index]))
    )


@dataclass
class _Cut:
    index: int
    reached: threading.Event = field(default_factory=threading.Event)
    release: threading.Event = field(default_factory=threading.Event)
    snapshot: dict | None = None


def _video_read_json_579(path):
    return json.loads(path.read_text(encoding='utf-8'))


def _video_write_json_579(path, value):
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(value), encoding='utf-8')
    temp.replace(path)


@contextmanager
def _stub(root, *cuts):
    calls = []
    unavailable = set()
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def _reply(self, status, body, mime='application/json'):
            if mime == 'application/json':
                body = json.dumps(body).encode()
            self.send_response(status)
            self.send_header('Content-Type', mime)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

        def do_POST(self):
            self.rfile.read(int(self.headers['Content-Length']))
            with lock:
                calls.append(('POST', self.path))
                index = sum(method == 'POST' for method, _ in calls)
            if self.path != SUBMIT:
                self._reply(404, {})
                return
            self._reply(200, {'task_id': _job(index), 'status': 'processing'})

        def do_GET(self):
            cut = None
            with lock:
                calls.append(('GET', self.path))
                next_cut = next((candidate for candidate in cuts if not candidate.reached.is_set()), None)
                if next_cut and self.path == _poll(next_cut.index):
                    cut = next_cut
                    # No response has been returned, so the Store is still at this exact poll boundary.
                    try:
                        canvas_path, = (root / 'projects').glob('*/canvas.json')
                        cut.snapshot = _video_read_json_579(canvas_path)
                    finally:
                        cut.reached.set()
            if cut and not cut.release.wait(40):
                self._reply(500, {'error': 'test did not release gated poll'})
                return
            for index in range(1, 5):
                if self.path == _poll(index):
                    if index in unavailable:
                        self._reply(403, {'error': 'original task is temporarily inaccessible'})
                    else:
                        self._reply(200, {'status': 'succeeded', 'video_url': base + _video_asset_path_579(index)})
                    return
                if self.path == _video_asset_path_579(index):
                    self._reply(200, _video(index), 'video/mp4')
                    return
            self._reply(404, {})

        def log_message(self, *_args):
            pass

    with QuietThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        base = f'http://127.0.0.1:{server.server_port}'
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield base, calls, unavailable
        finally:
            for cut in cuts:
                cut.release.set()
            server.shutdown()
            thread.join(timeout=2)


def _payload(count, revision, key='video-siblings'):
    return {
        'prompt': 'find all original video tasks', 'routing_mode': 'manual', 'provider_id': PROVIDER,
        'model': MODEL, 'duration': 5, 'n': count, 'result_node_id': NODE_ID, 'base_revision': revision,
        'idempotency_key': key,
    }


async def _get_json(client, url, **kwargs):
    response = await client.get(url, **kwargs)
    assert response.status_code == 200, response.text
    return response.json()


async def _wait_for_terminal(client, task_url, *, recover=False):
    status = await _get_json(client, task_url, params={'recover': 'true'} if recover else None)
    deadline = asyncio.get_running_loop().time() + 24
    while status['status'] in {'pending', 'queued', 'running'}:
        assert asyncio.get_running_loop().time() < deadline, status
        await asyncio.sleep(0.03)
        status = await _get_json(client, task_url)
    return status


async def _child(root, base, count, phase, *, park=True, assign=setattr, poll_interval=FAST_POLL_579):
    import httpx

    import main
    from app.services import generation
    from firefly_projects import ProjectStore

    if poll_interval is not None:
        assign(generation, 'VIDEO_POLL_MIN_INTERVAL', poll_interval)
        assign(generation, 'IMAGE_POLL_INTERVAL', poll_interval)

    config = root / 'providers.json'
    provider = {
        'id': PROVIDER, 'name': 'Local sibling provider', 'enabled': True,
        'protocol': 'openai', 'base_url': base, 'video_models': [MODEL],
        'video_model_capabilities': {MODEL: {
            'sizes': ['1280x720'], 'aspect_ratios': ['16:9'], 'resolutions': ['720p'],
            'min_duration': 5, 'max_duration': 5,
        }},
    }
    if phase == 'drift':
        provider['video_generation_endpoint'] = '/not-the-original-submit'
    config.write_text(json.dumps([provider]), encoding='utf-8')
    assign(main, 'API_PROVIDERS_FILE', str(config))
    assign(main, 'provider_env_key_value', lambda provider_id: 'local-stub-key' if provider_id == PROVIDER else '')
    assign(main, 'GLOBAL_LOOP', asyncio.get_running_loop())

    async def allow_stub_assets(locator, label):
        assert locator in {base + _video_asset_path_579(index) for index in range(1, count + 1)}, (locator, label)
        return locator, {}, {}

    # Only the loopback asset security check is substituted; HTTP streaming,
    # validation, worker scheduling and Store writes all run production code.
    assign(generation, 'ensure_public_generation_target', allow_stub_assets)
    store = ProjectStore(root / 'projects', snapshot_delay=3600)
    assign(main, 'FIREFLY_PROJECT_STORE', store)
    if phase == 'flush-fault':
        real_flush = store.flush
        fault = root / 'injected-store-failure'

        def fail_one_receipt_flush(project_id, **kwargs):
            if not fault.exists():
                canvas = store.open_project(project_id)['canvas']
                if any(item.get('binding') and item.get('task_id') == _job(2)
                       for item in _nested_dicts(_video_node(canvas).get('pendingTasks'))):
                    fault.touch()
                    raise OSError('injected failure while flushing second paid receipt')
            return real_flush(project_id, **kwargs)

        store.flush = fail_one_receipt_flush
    closed = False
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main.app), base_url='http://127.0.0.1',
            headers={'origin': 'http://127.0.0.1'},
        ) as client:
            if phase in {'submit', 'shutdown', 'flush-fault'}:
                project_id = store.create_project('video sibling recovery')['id']
                store.apply_mutations(project_id, [
                    {'op': 'upsert_node', 'node': {'id': NODE_ID, 'type': 'smart-image', 'x': 0}},
                ], base_revision=0)
                project_url = f'/api/project-library/{project_id}'
                response = await client.post(project_url + '/video-generation-tasks', json=_payload(count, 1))
                assert response.status_code == 202, response.text
                task_id = response.json()['task_id']
                _video_write_json_579(root / 'identity.json', {'project_id': project_id, 'task_id': task_id})
                if phase == 'shutdown':
                    while not (root / 'request-normal-stop').is_file():
                        await asyncio.sleep(0.02)
                    await main.shutdown_event()
                    closed = True
                    return
            else:
                identity = _video_read_json_579(root / 'identity.json')
                project_id, task_id = identity['project_id'], identity['task_id']
                project_url = f'/api/project-library/{project_id}'

            task_url = project_url + f'/video-generation-tasks/{task_id}'
            report = {'poll_floor': generation.VIDEO_POLL_MIN_INTERVAL}
            if phase == 'manual':
                report['before'] = await _get_json(client, task_url)
            if phase == 'after-stop':
                before = (await _get_json(client, project_url))['canvas']
                report['before_history'] = [item for item in before['history'] if item.get('task_id') == task_id]
            report['task'] = await _wait_for_terminal(client, task_url, recover=phase == 'manual')
            canvas = (await _get_json(client, project_url))['canvas']
            report['node'] = _video_node(canvas)
            report['history'] = [item for item in canvas['history'] if item.get('task_id') == task_id]
            if phase == 'partial' and report['task']['status'] != 'succeeded':
                response = await client.post(
                    project_url + '/video-generation-tasks',
                    json=_payload(count, canvas['revision'], key='new-video-siblings'),
                )
                report['next_submission'] = [response.status_code, response.json()]

            assets = {}
            for item in report['node'].get('images', []):
                asset_id = item['asset_id']
                response = await client.get(project_url + f'/media/{asset_id}')
                assert response.status_code == 200, response.text
                assert response.headers['content-type'] == 'video/mp4'
                assets[asset_id] = response.content.hex()
            report['assets'] = assets
            if park:
                _video_write_json_579(root / f'{phase}.json', report)
                # The parent kills even completed steps, so Store.close cannot hide a missing flush.
                await asyncio.Event().wait()
            report['receipt_flush_injected'] = (root / 'injected-store-failure').is_file()
    finally:
        if not closed:
            try:
                if not park:
                    # The dedicated loop owns these workers. Drain before restoring config or closing the Store.
                    workers = asyncio.all_tasks() - {asyncio.current_task()}
                    if workers:
                        done, pending = await asyncio.wait(workers, timeout=5)
                        for worker in pending:
                            worker.cancel()
                        await asyncio.gather(*pending, return_exceptions=True)
                        for worker in done:
                            worker.result()
                        assert not pending, 'Terminal video work did not drain'
            finally:
                store.close()
    return report


def _video_terminal_report_579(root, base, count, phase='submit'):
    import main
    from app import core, project_activity
    from app.routers import api_project_library as router
    from app.services import generation

    # Only single-lifetime terminal cases share the imported app; cold/restart cases still use _launch.
    assert phase in {'submit', 'flush-fault'}
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv('NO_PROXY', '*')
        patch.setattr(main, 'GLOBAL_SETTINGS_FILE', str(root / 'global_settings.json'))
        patch.setattr(main, 'API_ENV_FILE', str(root / 'provider.env'))
        for name in ('CANVAS_TASKS', 'PROJECT_VIDEO_GENERATION_FUTURES', 'PROJECT_VIDEO_GENERATION_ORPHANS',
                     'PROJECT_LIFECYCLE_LOCKS'):
            empty = {}
            for module in (main, core, generation, router, project_activity):
                if hasattr(module, name):
                    patch.setattr(module, name, empty)
        for name in ('_MANUAL_VIDEO_POLLS', '_VIDEO_RESUME_WORKERS', '_VIDEO_LIVE_WORKERS'):
            patch.setattr(router, name, {})
        patch.setattr(router, '_VIDEO_STORE_WRITES', set())
        patch.setattr(router, '_VIDEO_SHUTDOWN_ACTIVE', False)
        return asyncio.run(_child(root, base, count, phase, park=False, assign=patch.setattr))


@functools.cache
def _child_pycache():
    # #691: children share one bytecode cache outside the worktree, so only the first one compiles the app.
    # Selected runs already pass such a cache (#694); full runs set none, so use one per test process.
    inherited = os.environ.get('PYTHONPYCACHEPREFIX')
    if inherited:
        return inherited
    path = tempfile.mkdtemp(prefix='firefly-579-pycache-')
    atexit.register(shutil.rmtree, path, ignore_errors=True)
    return path


@contextmanager
def _launch(root, base, count, phase='submit', *, poll_interval=FAST_POLL_579):
    env = {key: os.environ[key] for key in ('PATH', 'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'SYSTEMDRIVE')
           if key in os.environ}
    for key, folder in {
        'HOME': 'home', 'USERPROFILE': 'home', 'APPDATA': 'appdata', 'LOCALAPPDATA': 'localappdata',
        'XDG_CONFIG_HOME': 'xdg-config', 'XDG_CACHE_HOME': 'xdg-cache', 'XDG_DATA_HOME': 'xdg-data',
        'XDG_STATE_HOME': 'xdg-state', 'TEMP': 'tmp', 'TMP': 'tmp', 'TMPDIR': 'tmp',
        'FIREFLY_RUNTIME_ROOT': 'runtime', 'FIREFLY_PROJECTS_ROOT': 'projects',
    }.items():
        env[key] = str(root / folder)
        (root / folder).mkdir(exist_ok=True)
    env.update(PYTHONUTF8='1', PYTHONIOENCODING='utf-8', PYTHONPATH=str(Path.cwd()), FIREFLY_TEST_MODE='1',
               PYTHONPYCACHEPREFIX=_child_pycache())
    log = root / f'{phase}.log'
    poll = 'default' if poll_interval is None else repr(poll_interval)
    with log.open('wb') as output:
        process = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), str(root), base, str(count), phase, poll],
            cwd=Path.cwd(), env=env, stdout=output, stderr=subprocess.STDOUT,
        )
        try:
            yield process, log
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=10)


def _wait_for_process(process, log, condition, *, early_report=None):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if condition():
            return
        if early_report is not None and early_report.is_file():
            task = _video_read_json_579(early_report)['task']
            outputs = (task.get('result') or {}).get('video_items', [])
            pytest.fail(f"Process reached {task['status']!r} with {len(outputs)} outputs before gated GET")
        if process.poll() is not None:
            break
        time.sleep(0.02)
    pytest.fail(f'Video process did not reach the expected test boundary (exit={process.poll()}):\n'
                f'{log.read_text(encoding="utf-8")}')


def _crash(root, base, count, cut, phase='submit', *, poll_interval=FAST_POLL_579):
    with _launch(root, base, count, phase, poll_interval=poll_interval) as (process, log):
        _wait_for_process(process, log, lambda: cut.reached.is_set() and (root / 'identity.json').is_file(),
                          early_report=root / f'{phase}.json')
        assert cut.snapshot is not None
        process.kill()
        assert process.wait(timeout=10) != 0
    cut.release.set()
    return cut.snapshot


def _video_run_report_579(root, base, count, phase, *, poll_interval=FAST_POLL_579):
    path = root / f'{phase}.json'
    with _launch(root, base, count, phase, poll_interval=poll_interval) as (process, log):
        _wait_for_process(process, log, path.is_file)
        return _video_read_json_579(path)


def _video_node(canvas):
    return next(node for node in canvas['nodes'] if node['id'] == NODE_ID)


def _nested_dicts(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _nested_dicts(child)
    elif isinstance(value, list):
        for child in value:
            yield from _nested_dicts(child)


def _pending_owner(root, canvas):
    task_id = _video_read_json_579(root / 'identity.json')['task_id']
    owner, = [entry for entry in _video_node(canvas)['pendingTasks'] if entry['taskId'] == task_id]
    return owner


def _asset_ids(items):
    return [item['asset_id'] for item in items]


def _disk_assets(canvas):
    return {item['asset_id'] for item in _nested_dicts(_video_node(canvas)) if item.get('asset_id')}


def _assert_outputs(report, indices, status):
    assert report['task']['status'] == status
    history, = report['history']
    assert history['status'] == status
    result = report['task']['result']
    actual_ids = _asset_ids(result['video_items'])
    assert len(actual_ids) == len(set(actual_ids)) == len(indices)
    assert _asset_ids(history['outputs']) == actual_ids
    assert _asset_ids(report['node']['images']) == actual_ids
    assert not report['node'].get('pendingTasks')
    assert report['node']['outputKind'] == 'video'
    assert set(report['assets']) == set(actual_ids)
    assert [report['assets'][asset_id] for asset_id in actual_ids] == [_video(i).hex() for i in indices]


def _downloads(calls):
    return [path for method, path in calls if method == 'GET' and path.endswith('.mp4')]


def _expected_gets(indices):
    return [('GET', path) for i in indices for path in (_poll(i), _video_asset_path_579(i))]


@pytest.mark.parametrize('count', [2, 3], ids=['n2', 'n3'])
def test_paid_video_sibling_receipts_are_durable_before_first_get(tmp_path, count):
    cut = _Cut(1)
    with _stub(tmp_path, cut) as (base, calls, _unavailable):
        disk = _crash(tmp_path, base, count, cut)
        pending = _pending_owner(tmp_path, disk)
        assert pending['count'] == count
        jobs = [item['task_id'] for item in _nested_dicts(pending) if item.get('binding') and item.get('task_id')]
        assert set(jobs) == {_job(i) for i in range(1, count + 1)}
        assert calls == [('POST', SUBMIT)] * count + [('GET', _poll(1))]


@pytest.mark.parametrize(('count', 'first'), [(2, 1), (2, 2), (3, 1), (3, 2), (3, 3)],
                         ids=['n2-first', 'n2-last', 'n3-first', 'n3-second', 'n3-last'])
def test_restart_twice_only_gets_unarchived_original_siblings(tmp_path, count, first):
    second = min(first + 1, count)
    initial, restarted = _Cut(first), _Cut(second)
    # #691: the middle-slot case L1 keeps runs every lifetime on the production poll interval.
    poll = None if (count, first) == (3, 2) else FAST_POLL_579
    with _stub(tmp_path, initial, restarted) as (base, calls, _unavailable):
        first_disk = _crash(tmp_path, base, count, initial, poll_interval=poll)
        start_of_recovery = len(calls)
        second_disk = _crash(tmp_path, base, count, restarted, phase='restart', poll_interval=poll)
        start_of_final_recovery = len(calls)
        report = _video_run_report_579(tmp_path, base, count, 'finish', poll_interval=poll)
        assert report['poll_floor'] == (2.0 if poll is None else FAST_POLL_579)

        _assert_outputs(report, range(1, count + 1), 'succeeded')
        assert calls[:start_of_recovery] == (
            [('POST', SUBMIT)] * count + _expected_gets(range(1, first)) + [('GET', _poll(first))]
        )
        assert calls[start_of_recovery:start_of_final_recovery] == (
            _expected_gets(range(first, second)) + [('GET', _poll(second))]
        )
        assert calls[start_of_final_recovery:] == _expected_gets(range(second, count + 1))

        first_assets, second_assets = _disk_assets(first_disk), _disk_assets(second_disk)
        assert len(first_assets) == first - 1
        assert len(second_assets) == second - 1
        assert first_assets <= second_assets <= set(report['assets'])
        for disk in (first_disk, second_disk):
            owner = _pending_owner(tmp_path, disk)
            assert owner['count'] == count
            receipts = [slot['task_id'] for slot in _nested_dicts(owner) if slot.get('binding') and slot.get('task_id')]
            assert receipts == [_job(index) for index in range(1, count + 1)]

        replay = _video_run_report_579(tmp_path, base, count, 'reopen', poll_interval=poll)
        assert replay['poll_floor'] == report['poll_floor']
        _assert_outputs(replay, range(1, count + 1), 'succeeded')
        assert replay['assets'] == report['assets']
        assert calls[start_of_final_recovery:] == _expected_gets(range(second, count + 1))


@pytest.mark.parametrize('missing', [1, 2], ids=['first-slot', 'middle-slot'])
def test_unavailable_sibling_keeps_partial_outputs_and_manual_get_fills_gap(tmp_path, missing):
    count = 3
    earlier, later = list(range(1, missing)), list(range(missing + 1, count + 1))
    cut = _Cut(missing)
    with _stub(tmp_path, cut) as (base, calls, unavailable):
        _crash(tmp_path, base, count, cut)
        unavailable.add(missing)
        recovery_start = len(calls)
        partial = _video_run_report_579(tmp_path, base, count, 'partial')
        task = partial['task']
        assert task['status'] != 'succeeded'
        assert task['submission_unknown'] is True and task['can_recover'] is True
        _assert_outputs(partial, earlier + later, 'failed')
        status, response = partial['next_submission']
        assert status == 409
        assert response['detail']['code'] == 'video_submission_unknown'
        assert response['detail']['task_id'] == task['task_id']

        assert calls[:recovery_start] == [('POST', SUBMIT)] * count + _expected_gets(earlier) + [('GET', _poll(missing))]
        recovery = calls[recovery_start:]
        available_gets = _expected_gets(later)
        assert recovery[0] == ('GET', _poll(missing))
        assert recovery[-len(available_gets):] == available_gets
        original_job_paths = {_poll(missing), f'/v1/videos/generations/{_job(missing)}', f'/v1/tasks/{_job(missing)}'}
        assert all(method == 'GET' and path in original_job_paths for method, path in recovery[:-len(available_gets)])

        unavailable.clear()
        manual_start = len(calls)
        final = _video_run_report_579(tmp_path, base, count, 'manual')
        assert final['before']['status'] == 'failed'
        assert final['before']['can_recover'] is True
        _assert_outputs(final, [1, 2, 3], 'succeeded')
        assert final['task'].get('can_recover', False) is False
        assert final['task'].get('submission_unknown', False) is False
        assert set(partial['assets'].items()) <= set(final['assets'].items())
        prior_occurrences = {(item['asset_id'], item['output_id']) for item in partial['history'][0]['outputs']}
        final_occurrences = {(item['asset_id'], item['output_id']) for item in final['history'][0]['outputs']}
        assert prior_occurrences <= final_occurrences
        assert calls[manual_start:] == _expected_gets([missing])
        assert _downloads(calls) == [_video_asset_path_579(i) for i in earlier + later + [missing]]


def test_recovery_does_not_poll_a_reconfigured_video_path(tmp_path):
    cut = _Cut(2)
    with _stub(tmp_path, cut) as (base, calls, _unavailable):
        _crash(tmp_path, base, 2, cut)
        before_drift = list(calls)
        partial = _video_run_report_579(tmp_path, base, 2, 'drift')
        assert calls == before_drift
        task = partial['task']
        assert task['submission_unknown'] is True and task['can_recover'] is True
        _assert_outputs(partial, [1], 'failed')

        final = _video_run_report_579(tmp_path, base, 2, 'manual')
        _assert_outputs(final, [1, 2], 'succeeded')
        assert set(partial['assets'].items()) <= set(final['assets'].items())
        assert calls == [('POST', SUBMIT)] * 2 + _expected_gets([1]) + [('GET', _poll(2))] + _expected_gets([2])


def test_normal_shutdown_preserves_archived_and_pending_video_siblings(tmp_path):
    cut = _Cut(2)
    with _stub(tmp_path, cut) as (base, calls, _unavailable):
        with _launch(tmp_path, base, 3, 'shutdown') as (process, log):
            _wait_for_process(process, log, lambda: cut.reached.is_set() and (tmp_path / 'identity.json').is_file())
            (tmp_path / 'request-normal-stop').touch()
            _wait_for_process(process, log, lambda: process.poll() == 0)
        cut.release.set()
        project_id = _video_read_json_579(tmp_path / 'identity.json')['project_id']
        stopped_disk = _video_read_json_579(tmp_path / 'projects' / project_id / 'canvas.json')
        report = _video_run_report_579(tmp_path, base, 3, 'after-stop')
        _assert_outputs(report, [1, 2, 3], 'succeeded')
        assert report['before_history'] == []
        assert _pending_owner(tmp_path, stopped_disk)['count'] == 3
        assert _disk_assets(stopped_disk) == {_asset_ids(report['history'][0]['outputs'])[0]}
        assert calls == [('POST', SUBMIT)] * 3 + _expected_gets([1]) + [('GET', _poll(2))] + _expected_gets([2, 3])


def test_receipt_flush_failure_stops_before_original_get(tmp_path):
    with _stub(tmp_path) as (base, calls, _unavailable):
        report = _video_terminal_report_579(tmp_path, base, 3, 'flush-fault')
        assert report['receipt_flush_injected']
        assert (tmp_path / 'injected-store-failure').is_file()
        assert report['task']['status'] != 'succeeded'
        assert report['task']['submission_unknown'] is True
        assert calls == [('POST', SUBMIT)] * 2


if __name__ == '__main__':
    root_arg, base_arg, count_arg, phase_arg, poll_arg = sys.argv[1:]
    asyncio.run(_child(Path(root_arg), base_arg, int(count_arg), phase_arg,
                       poll_interval=None if poll_arg == 'default' else float(poll_arg)))
