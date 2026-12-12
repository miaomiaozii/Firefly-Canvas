"""#624: exercise original-result retrieval over real, stalled loopback HTTP."""

import asyncio
import hashlib
import http.client
import io
import json
import os
import random
import re
import secrets
import subprocess
import sys
import threading
import time
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest
from PIL import Image

SEGMENT = 300_000
INTERRUPTED_BYTES = 27_123
DIMENSIONS = (800, 666)
MUTABLE_READ_TIMEOUT = 1.50
WORKER_TIMEOUT = 40
PRIVATE_ROOTS = (
    'HOME USERPROFILE APPDATA LOCALAPPDATA TMP TEMP TMPDIR PI_CODING_AGENT_DIR '
    'PI_CODING_AGENT_SESSION_DIR CODEX_HOME XDG_CONFIG_HOME XDG_CACHE_HOME '
    'XDG_DATA_HOME XDG_STATE_HOME FIREFLY_RUNTIME_ROOT FIREFLY_PROJECTS_ROOT'
).split()


def _live_624_png(seed):
    image = Image.frombytes('RGB', DIMENSIONS, random.Random(seed).randbytes(3 * 800 * 666))
    buffer = io.BytesIO()
    # No compression makes both distinct representations the same size.
    image.save(buffer, 'PNG', compress_level=0)
    return buffer.getvalue()


def _live_624_sha(payload):
    return hashlib.sha256(payload).hexdigest()


@pytest.fixture(scope='module')
def live_624_images():
    first, replacement = _live_624_png(624), _live_624_png(625)
    assert 1_590_000 < len(first) == len(replacement) < 1_610_000
    assert first[:SEGMENT] != replacement[:SEGMENT]
    return first, replacement


class _Live624Origin:
    def __init__(self, root, case, live_624_images):
        self.root, self.case = root, case
        self.original, self.replacement = live_624_images
        # A port from bind(0) can be one another local client keeps calling: with the dynamic range at
        # 1024-15000 and ports handed out in order, full load sweeps it within minutes (#765: a GET whose
        # path carried a JWT, which nothing in the repository mints). Only the worker knows this token, so
        # every request the product sends is traced; foreign ones get no index in the scripted replies.
        self.path = f'/{secrets.token_urlsafe(16)}/synthetic.png'
        self.foreign = []
        self.requests = []
        self.stop = threading.Event()
        self.stalled = threading.Event()
        self.lock = threading.Lock()

    @property
    def final(self):
        return self.replacement if self.case in {'changed-total', 'full-replacement'} else self.original

    def reply(self, handler):
        range_header = handler.headers.get('Range')
        if not handler.path.startswith(self.path.rpartition('/')[0] + '/'):
            with self.lock:
                self.foreign.append({'method': handler.command, 'path': handler.path,
                                     'agent': handler.headers.get('User-Agent'), 'peer': handler.client_address})
            handler.send_error(404)
            return
        with self.lock:
            index = len(self.requests)
            record = {'method': handler.command, 'path': handler.path, 'range': range_header,
                      'if_range': handler.headers.get('If-Range'), 'encoding': handler.headers.get('Accept-Encoding')}
            self.requests.append(record)
        if handler.command != 'GET' or handler.path != self.path or index > 8:
            handler.send_error(400)
            return
        match = re.fullmatch(r'bytes=([0-9]+)-', range_header or '')
        if range_header and not match:
            handler.send_error(400)
            return
        offset = int(match[1]) if match else 0
        data = self.original
        limit = SEGMENT
        if self.case in {'changed-total', 'full-replacement'} and index:
            # Inspect the part before the new 200 headers can make a client truncate it.
            if self.case == 'changed-total' and index == 2:
                part = Path(_live_624_prepared(self.root)['part'])
                record['part_before_request'] = part.stat().st_size if part.exists() else None
            limit = None
            data = self.replacement
            if self.case == 'changed-total' and offset and index == 1:
                # Internally consistent 206; only its representation total is wrong.
                data += b'x' * 137
            elif self.case == 'full-replacement':
                offset = 0
        elif self.case == 'crash':
            limit = None if index else INTERRUPTED_BYTES
        elif self.case == 'outer-timeout' and index:
            limit = None
        if offset >= len(data):
            handler.send_error(416)
            return
        record['status'] = 206 if offset else 200
        handler.send_response(record['status'])
        handler.send_header('Content-Type', 'image/png')
        handler.send_header('Accept-Ranges', 'bytes')
        handler.send_header('Cache-Control', 'public, max-age=5184000' + ('' if self.case == 'mutable' else ', immutable'))
        handler.send_header('Content-Length', str(len(data) - offset))
        if offset:
            handler.send_header('Content-Range', f'bytes {offset}-{len(data) - 1}/{len(data)}')
        if self.case == 'full-replacement':
            handler.send_header('Content-Encoding', 'identity')
        body = data[offset:] if limit is None else data[offset:offset + limit]
        held = len(body) < len(data) - offset
        if held:
            record['stalled_after'] = len(body)
            if self.case not in {'mutable', 'crash'}:
                handler.send_header('X-Fixture-Held-Body', '1')
        handler.end_headers()
        try:
            for start in range(0, len(body), 30_000):
                if start and self.stop.wait(0.004):
                    return
                handler.wfile.write(body[start:start + 30_000])
                handler.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return  # The client can reject a bad 206 without consuming it.
        if held:
            self.stalled.set()
            # Keep the stalled socket open; an early EOF would not exercise either read clock.
            self.stop.wait(WORKER_TIMEOUT + 5)

    def assert_trace(self, offsets, statuses):
        expected = [(None if start is None else f'bytes={start}-', status)
                    for start, status in zip(offsets, statuses, strict=True)]
        assert self.requests
        assert all((r['method'], r['path'], r['if_range'], r['encoding']) ==
                   ('GET', self.path, None, 'identity') for r in self.requests), self.requests
        assert [(r['range'], r.get('status')) for r in self.requests] == expected


@contextmanager
def _live_624_origin(root, case, live_624_images):
    # 本文件也作为 -I 子进程脚本运行，那时仓库根不在 sys.path 上，顶层 import tests.* 会失败（#755）。
    from tests.quiet_server import QuietThreadingHTTPServer

    origin = _Live624Origin(root, case, live_624_images)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            origin.reply(self)

        do_POST = do_GET

        def log_message(self, *_args):
            pass

    with QuietThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        origin.port = server.server_port
        origin.url = f'http://127.0.0.1:{origin.port}{origin.path}'
        thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.02}, daemon=True)
        thread.start()
        try:
            yield origin
        finally:
            origin.stop.set()
            server.shutdown()
            thread.join()


def _live_624_prepared(root):
    return json.loads((root / 'prepared.json').read_text(encoding='utf-8'))


@contextmanager
def _live_624_worker(root, origin, mode):
    # Do not inherit proxies, API credentials, Python overrides or the installed app's roots.
    env = {key: os.environ[key] for key in ('SYSTEMROOT', 'WINDIR') if key in os.environ}
    env['FIREFLY_TEST_MODE'] = '1'
    for key in PRIVATE_ROOTS:
        path = root / key.lower()
        path.mkdir(exist_ok=True)
        env[key] = str(path)
    script = Path(__file__).resolve()
    # An external copy can exercise a detached baseline without writing into that checkout.
    repo = script.parents[1] if script.parent.name == 'tests' else Path.cwd()
    assert (repo / 'app' / 'services' / 'result_downloads.py').is_file()
    log = root / (mode + '.log')
    with log.open('wb') as output:
        process = subprocess.Popen([sys.executable, '-I', '-B', '-X', 'utf8', str(script), mode, str(root),
                                    origin.url, _live_624_sha(origin.final)], cwd=repo, env=env,
                                   stdout=output, stderr=subprocess.STDOUT)
        try:
            yield process, log
        finally:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)


def _run_live_624_worker(origin, mode='fetch'):
    with _live_624_worker(origin.root, origin, mode) as (process, log):
        assert process.wait(timeout=WORKER_TIMEOUT) == 0, log.read_text(encoding='utf-8', errors='replace')
    return json.loads((origin.root / 'outcome.json').read_text(encoding='utf-8'))


def _live_624_body_interruptions(outcome):
    return [(m['failure_class'], m['response_raw_entity_bytes']) for m in outcome['metrics']
            if m['event'] == 'transport' and m['failure_phase'] == 'body']


def _assert_live_624_saved(origin, outcome):
    assert outcome['status'] == 'succeeded', outcome
    assert outcome['media_count'] == 1
    assert outcome['output_id'] == _live_624_prepared(origin.root)['output_id']
    assert outcome['dimensions'] == list(DIMENSIONS)
    assert outcome['size'] == len(origin.final)
    assert outcome['sha256'] == _live_624_sha(origin.final)
    assert not Path(_live_624_prepared(origin.root)['part']).exists()
    assert not Path(_live_624_prepared(origin.root)['receipt']).exists()


def test_foreign_requests_on_the_fixture_port_stay_out_of_the_trace(tmp_path, live_624_images):
    jwt = '/session/eyJhbGciOiJIUzI1NiJ9.eyJpYXQiOjE3OTcwNDM4ODh9.RIu94GJBvNJtkOqjBKTlifkaBJcfTQTrTNhux-hMunw'
    with _live_624_origin(tmp_path, 'mutable', live_624_images) as origin:
        statuses = []
        product = [('POST', origin.path), ('GET', origin.path + '/v1/tasks')]
        for method, path in (('GET', jwt), ('GET', '/synthetic.png'), *product):
            connection = http.client.HTTPConnection('127.0.0.1', origin.port, timeout=5)
            try:
                connection.request(method, path)
                statuses.append(connection.getresponse().status)
            finally:
                connection.close()
        assert statuses == [404, 404, 400, 400]
        assert [(r['method'], r['path']) for r in origin.foreign] == [('GET', jwt), ('GET', '/synthetic.png')]
        # Wrong requests under the worker's own URL are still the product's and stay in the trace.
        assert [(r['method'], r['path']) for r in origin.requests] == product


@pytest.mark.allow_child('python', reason='Run the -I download worker with its own audit hook and temporary loopback origin')
def test_immutable_resumes_at_every_real_body_stall(tmp_path, live_624_images):
    with _live_624_origin(tmp_path, 'immutable', live_624_images) as origin:
        outcome = _run_live_624_worker(origin, 'watchdog')
        interruptions = _live_624_body_interruptions(outcome)
        assert outcome['status'] == 'succeeded', (
            outcome['status'], [r['range'] for r in origin.requests], interruptions)
        origin.assert_trace([None] + [n * SEGMENT for n in range(1, 6)], [200] + [206] * 5)
        assert [r.get('stalled_after') for r in origin.requests] == [SEGMENT] * 5 + [None]
        # Verified prefixes are interrupted by the progress watchdog before HTTPX's socket timeout.
        assert interruptions == [('CancelledError', SEGMENT)] * 5
        assert outcome['retry_delays'] == []
        _assert_live_624_saved(origin, outcome)


@pytest.mark.allow_child('python', reason='Run the -I download worker with its own audit hook against a temporary loopback body stall')
def test_immutable_uses_disk_offset_after_real_httpx_body_timeout(tmp_path, live_624_images):
    with _live_624_origin(tmp_path, 'outer-timeout', live_624_images) as origin:
        outcome = _run_live_624_worker(origin, 'outer-timeout')
        origin.assert_trace([None, SEGMENT], [200, 206])
        assert [r.get('stalled_after') for r in origin.requests] == [SEGMENT, None]
        assert _live_624_body_interruptions(outcome) == [('ReadTimeout', SEGMENT)]
        assert outcome['retry_delays'] == [1]
        _assert_live_624_saved(origin, outcome)


@pytest.mark.allow_child('python', reason='Run the -I download worker with its own audit hook against a temporary loopback mutable origin')
def test_same_stalls_without_immutable_never_resume(tmp_path, live_624_images):
    with _live_624_origin(tmp_path, 'mutable', live_624_images) as origin:
        outcome = _run_live_624_worker(origin)
        origin.assert_trace([None] * 4, [200] * 4)
        assert _live_624_body_interruptions(outcome) == [('ReadTimeout', SEGMENT)] * 4
        assert outcome['status'] == 'download_failed'
        assert outcome['media_count'] == 0 and outcome['output_id'] is None
        assert outcome['retry_delays'] == [1, 3, 10]
        assert Path(_live_624_prepared(tmp_path)['part']).read_bytes() == origin.original[:SEGMENT]


@pytest.mark.parametrize(('case', 'offsets', 'statuses'), [
    ('changed-total', [None, SEGMENT, None], [200, 206, 200]),
    ('full-replacement', [None, SEGMENT], [200, 200]),
])
@pytest.mark.allow_child('python', reason='Run the -I download worker with its own audit hook against temporary loopback range responses')
def test_unusable_range_never_appends_another_representation(tmp_path, live_624_images, case, offsets, statuses):
    with _live_624_origin(tmp_path, case, live_624_images) as origin:
        outcome = _run_live_624_worker(origin, 'watchdog')
        origin.assert_trace(offsets, statuses)
        assert [r.get('stalled_after') for r in origin.requests] == [SEGMENT] + [None] * (len(offsets) - 1)
        assert _live_624_body_interruptions(outcome) == [('CancelledError', SEGMENT)]
        if case == 'changed-total':
            assert origin.requests[-1]['part_before_request'] is None
        _assert_live_624_saved(origin, outcome)


@pytest.mark.allow_child('python', reason='Run and restart the -I download worker with its own audit hook, temporary disk state and a loopback origin')
def test_force_kill_reopens_receipt_and_resumes_from_disk_size(tmp_path, live_624_images):
    with _live_624_origin(tmp_path, 'crash', live_624_images) as origin:
        with _live_624_worker(tmp_path, origin, 'interrupt') as (process, log):
            end = time.monotonic() + WORKER_TIMEOUT
            while not origin.stalled.wait(0.05) and process.poll() is None and time.monotonic() < end:
                pass
            assert origin.stalled.is_set(), log.read_text(encoding='utf-8', errors='replace')
            prepared = _live_624_prepared(tmp_path)
            part = Path(prepared['part'])
            end = time.monotonic() + 5
            while process.poll() is None and time.monotonic() < end:
                if part.exists() and part.stat().st_size >= INTERRUPTED_BYTES:
                    break
                time.sleep(0.01)
            assert process.poll() is None, log.read_text(encoding='utf-8', errors='replace')
            assert part.stat().st_size == INTERRUPTED_BYTES
            process.kill()
            assert process.wait(timeout=5) != 0
            first_pid = process.pid
        receipt = json.loads(Path(prepared['receipt']).read_text(encoding='utf-8'))
        item, = receipt['items']
        assert receipt['history_id'] == prepared['history_id'] and item['id'] == prepared['item_id']
        assert item['status'] == 'downloading' and item['url'] == origin.url
        assert item['etag'] == '' and item['total_bytes'] == len(origin.final)
        disk_size = part.stat().st_size
        assert 0 <= item['downloaded_bytes'] < disk_size == INTERRUPTED_BYTES
        assert part.read_bytes() == origin.original[:disk_size]
        assert not (tmp_path / 'outcome.json').exists()
        outcome = _run_live_624_worker(origin, 'restart')
        assert outcome['pid'] != first_pid
        origin.assert_trace([None, disk_size], [200, 206])
        _assert_live_624_saved(origin, outcome)


def _live_624_expire_held_reads(rd, mode):
    held_body = ContextVar('held_immutable_body', default=None)
    consume = rd._ReadWindow.consume

    async def watch_body(window, response, path, offset, goal, progress, *, resumable):
        token = held_body.set((response, path, offset) if 'X-Fixture-Held-Body' in response.headers else None)
        try:
            return await consume(window, response, path, offset, goal, progress, resumable=resumable)
        finally:
            held_body.reset(token)

    def at_held_read():
        body = held_body.get()
        if body is None:
            return False
        response, path, offset = body
        if response.num_bytes_downloaded != SEGMENT:
            return False
        assert path.stat().st_size == offset + SEGMENT
        return True

    rd._ReadWindow.consume = watch_body
    # Healthy headers and bodies keep their real budgets. Only the next read on a marked
    # socket can expire early, once the entire held prefix is persisted by the downloader.
    if mode == 'outer-timeout':
        from httpcore._backends.anyio import AnyIOStream

        read = AnyIOStream.read

        async def timed_read(stream, max_bytes, timeout=None):
            # The real backend still times out the socket and HTTPX maps it to ReadTimeout.
            return await read(stream, max_bytes, timeout=0 if at_held_read() else timeout)

        AnyIOStream.read = timed_read
    else:
        class ReadClock:
            def __getattr__(self, name):
                return getattr(asyncio, name)

            @asynccontextmanager
            async def timeout_at(self, when):
                async with asyncio.timeout_at(when) as deadline:
                    if at_held_read():
                        deadline.reschedule(asyncio.get_running_loop().time())
                    yield deadline

        rd.asyncio = ReadClock()


def _live_624_worker_main(mode, root, url, digest):
    from urllib.parse import urlsplit

    # Audit before application imports; Windows asyncio uses loopback for its internal socketpair.
    def guard(event, args):
        if event in {'socket.connect', 'socket.bind', 'socket.sendto'}:
            address = args[-1]
            if not isinstance(address, tuple) or address[0] != '127.0.0.1':
                raise AssertionError(f'non-loopback socket: {event} {address!r}')
        elif event in {'socket.getaddrinfo', 'socket.gethostbyname', 'socket.gethostbyname_ex'}:
            if args[0] not in ('127.0.0.1', b'127.0.0.1'):
                raise AssertionError(f'non-loopback DNS: {args[0]!r}')

    sys.addaudithook(guard)
    sys.path.insert(0, os.getcwd())
    import main
    from app import core
    from app.services import image_transport, result_downloads as rd

    store = main.FIREFLY_PROJECT_STORE
    assert store.root == Path(os.environ['FIREFLY_PROJECTS_ROOT']).resolve()
    assert Path(main.API_ENV_FILE).is_relative_to(Path(os.environ['FIREFLY_RUNTIME_ROOT']))
    assert urlsplit(url).hostname == '127.0.0.1'

    async def resolve(target):
        # The production resolver correctly refuses localhost; allow only this exact fixture URL.
        assert target == url
        return url, {}, {}

    async def allow_fixture_get(request):
        assert request.method == 'GET' and str(request.url) == url
        assert 'Authorization' not in request.headers and 'Cookie' not in request.headers

    create_client = image_transport.create_image_transport_client
    assert (rd.STALL_SECONDS, rd._READ_TIMEOUT, rd.BACKOFF) == (15.0, 90.0, (1, 3, 10))
    if mode == 'fetch':
        # The mutable origin supplies neither a validator nor an immutable receipt, so
        # only HTTPX's per-read cap governs its whole bodies.
        rd._READ_TIMEOUT = MUTABLE_READ_TIMEOUT
    elif mode in {'watchdog', 'outer-timeout'}:
        _live_624_expire_held_reads(rd, mode)

    def timed_client(*args, **kwargs):
        assert kwargs['phase_tag'] == 'download' and kwargs['trust_env'] is False
        assert kwargs['timeout'].read == rd._READ_TIMEOUT
        kwargs['event_hooks'] = {'request': [allow_fixture_get]}
        return create_client(*args, **kwargs)

    delays = []

    async def retry_delay(seconds):
        delays.append(seconds)
        await asyncio.sleep(seconds * 0.005)

    async def broadcast(*_args):
        pass

    image_transport.create_image_transport_client = timed_client
    core.ensure_public_generation_target = resolve
    rd.retry_delay = retry_delay
    main.manager.broadcast_canvas_updated = broadcast
    main.api_headers = lambda **_kwargs: {}
    provider = {'id': 'fixture-only', 'base_url': url, 'protocol': 'openai'}
    queue = rd.downloads(main)

    async def retrieve():
        if mode == 'restart':
            prepared = _live_624_prepared(root)
            project, history_id = prepared['project'], prepared['history_id']
            await queue.startup()
        else:
            project = store.create_project('Local result retrieval fixture')['id']
            store.apply_mutations(project, [{'op': 'upsert_node', 'node': {
                'id': 'result', 'type': 'smart-image', 'images': []}}], base_revision=0)
            task = 'task-local'
            store.begin_image_generation(project, 'result', {'taskId': task, 'count': 1,
                                         'providerId': provider['id']}, base_revision=1)
            history_id = 'generation-' + 'a' * 32
            history = {'id': history_id, 'task_id': task, 'result_node_id': 'result',
                       'created_at': round(time.time() * 1000), 'actual_provider_id': provider['id'],
                       'actual_model': 'fixture-model', 'outputs': [], 'prompt': 'synthetic fixture'}
            candidate = {'type': 'url', 'value': url, 'sha256': digest}
            ids = await queue.checkpoint(project, history, [candidate], {'task_id': 'accepted-local'}, provider)
            item_id = ids[id(candidate)]
            receipt = queue.load(history_id, project)
            part = store.image_result_download_path(project, 'result', task, history_id, receipt['generation'], item_id)
            prepared = {'project': project, 'history_id': history_id, 'item_id': item_id,
                        'output_id': receipt['items'][0]['output_id'], 'part': str(part),
                        'receipt': str(store.image_result_download_queue_path(project, history_id))}
            (root / 'prepared.json').write_text(json.dumps(prepared), encoding='utf-8')
            await queue.resume(project, history_id)
        record = next(h for h in store.canvas(project)['history'] if h['id'] == history_id)
        output = next(iter(record['outputs']), None)
        media = store.list_media(project)
        outcome = {'pid': os.getpid(), 'status': record['status'], 'media_count': len(media),
                   'metrics': record['download']['items'][0]['transport_metrics'], 'retry_delays': delays,
                   'output_id': output['output_id'] if output else None}
        if output:
            payload = Path(store.media_record(project, output['asset_id'])['path']).read_bytes()
            outcome.update(size=len(payload), sha256=_live_624_sha(payload), dimensions=[output['natural_w'], output['natural_h']])
        (root / 'outcome.json').write_text(json.dumps(outcome), encoding='utf-8')

    try:
        asyncio.run(retrieve())
    finally:
        store.close()


if __name__ == '__main__':
    _live_624_worker_main(sys.argv[1], Path(sys.argv[2]), *sys.argv[3:])
