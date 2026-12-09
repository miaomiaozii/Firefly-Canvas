"""Issue #580: exercise retrieval, persistence and concurrency against a loopback origin."""
import asyncio
import hashlib
import io
import re
import threading
import time
import uuid
from contextlib import asynccontextmanager
from contextvars import ContextVar
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from PIL import Image


def _png_580(index=0, *, large=False, dimensions=None):
    size = dimensions or ((1400, 1024) if large else (13, 11))
    image = Image.new('RGB', size, (index + 1, 67, 121))
    data = io.BytesIO()
    image.save(data, 'PNG', compress_level=0)
    return data.getvalue()


class _OriginHandler580(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *_):
        pass

    def do_GET(self):
        self._serve_580()

    def do_HEAD(self):
        self._serve_580()

    def do_POST(self):
        self._serve_580()

    def _serve_580(self):
        origin = self.server
        range_header = self.headers.get('Range')
        match = re.fullmatch(r'bytes=(\d+)-(\d*)', range_header or '')
        span = (int(match[1]), int(match[2]) if match[2] else None) if match else None
        with origin.changed:
            body, mode, gate = origin.routes.get(self.path, (b'', '', None))
            get = bool(body and self.command == 'GET')
            segment = bool(get and span and span != (0, 0))
            pause_body = mode in ('interrupt-body', 'finish-late')
            inject = (segment and mode in origin.faults) or (get and pause_body)
            fault = inject and self.path not in origin.injected
            request = SimpleNamespace(method=self.command, path=self.path, range_header=range_header,
                                      span=span, if_range=self.headers.get('If-Range'),
                                      validator=self.headers.get('If-Range') or self.headers.get('If-Match'),
                                      fault=fault, status=None, sent=0)
            origin.requests.append(request)
            if get:
                origin.active += 1
                origin.peak = max(origin.peak, origin.active)
            if segment:
                origin.active_segments += 1
                gate = origin.range_gates.get(self.path, gate)
            if fault:
                origin.injected.add(self.path)
            origin.changed.notify_all()
        try:
            if not body or self.command not in ('GET', 'HEAD'):
                self.send_error(405)
                return
            if gate and not pause_body and self.command == 'GET' and not gate.wait(12):
                self.send_error(504)
                return
            etag = 'W/"w580-original"' if mode == 'weak-etag' else '"w580-original"'
            total = len(body)
            status, content_range = 200, None
            if span and mode != 'no-range' and not (fault and mode == 'segment-200'):
                start, end = span
                end = end if end is not None else total - 1
                status = 206
                body = body[start:end + 1]
                content_range = f'bytes {start}-{end}/{total}'
                if fault and mode == 'bad-content-range':
                    content_range = f'bytes {start}-{end}/{total + 1}'
                if fault and mode == 'changed-etag':
                    etag = '"w580-replaced"'
            request.status = status
            self.send_response(status)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Content-Type', 'image/png')
            self.send_header('ETag', etag)
            if mode != 'no-range':
                self.send_header('Accept-Ranges', 'bytes')
            if content_range:
                self.send_header('Content-Range', content_range)
            if fault and mode == 'stall':
                self.send_header('X-Fixture-Held-Body', '1')
            self.end_headers()
            if self.command == 'GET':
                if fault and pause_body:
                    self.wfile.write(body[:origin.stall_bytes])
                    request.sent = origin.stall_bytes
                    if not gate.wait(20) or mode == 'interrupt-body':
                        self.close_connection = True
                        return
                    self.wfile.write(body[origin.stall_bytes:])
                    request.sent = len(body)
                elif fault and mode == 'stall':
                    self.wfile.write(body[:origin.stall_bytes])
                    request.sent = origin.stall_bytes
                    origin.release_stall.wait(12)
                else:
                    self.wfile.write(body)
                    request.sent = len(body)
        except (BrokenPipeError, ConnectionResetError):
            # The downloader may close a header probe or reject a segment before reading its body.
            pass
        finally:
            if get:
                with origin.changed:
                    origin.active -= 1
                    origin.active_segments -= segment
                    origin.changed.notify_all()


class _LoopbackOrigin580(ThreadingHTTPServer):
    daemon_threads = True
    faults = {'segment-200', 'bad-content-range', 'changed-etag', 'stall'}
    stall_bytes = 128 * 1024

    def __init__(self):
        super().__init__(('127.0.0.1', 0), _OriginHandler580)
        assert self.server_port != 3000
        self.base = f'http://127.0.0.1:{self.server_port}'
        self.changed = threading.Condition()
        self.active = self.peak = self.active_segments = 0
        self.routes = {}
        self.range_gates = {}
        self.requests = []
        self.injected = set()
        self.release_stall = threading.Event()

    def wait_for_active_580(self, count, timeout=4, *, ranges=False):
        with self.changed:
            return self.changed.wait_for(lambda: (self.active_segments if ranges else self.active) >= count, timeout)

    def ranged_580(self):
        return [r for r in self.requests if r.method == 'GET' and r.range_header and r.span != (0, 0)]


@pytest.fixture
def retrieval_580(tmp_path, monkeypatch):
    for key in ('HOME USERPROFILE APPDATA LOCALAPPDATA TMP TEMP TMPDIR PI_CODING_AGENT_DIR '
                'PI_CODING_AGENT_SESSION_DIR CODEX_HOME XDG_CONFIG_HOME XDG_CACHE_HOME '
                'XDG_DATA_HOME XDG_STATE_HOME FIREFLY_RUNTIME_ROOT FIREFLY_PROJECTS_ROOT').split():
        root = tmp_path / key.lower()
        root.mkdir()
        monkeypatch.setenv(key, str(root))
    from app import core
    from app.services import result_downloads
    from firefly_projects import ProjectStore

    origin = _LoopbackOrigin580()
    thread = threading.Thread(target=origin.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
    store = ProjectStore(tmp_path / 'projects', snapshot_delay=0)
    app = SimpleNamespace(
        FIREFLY_PROJECT_STORE=store,
        project_store_call=lambda op, *args, **kwargs: getattr(store, op)(*args, **kwargs),
        api_headers=lambda **_: {},
        manager=SimpleNamespace(broadcast_canvas_updated=AsyncMock()),
    )
    provider = {'id': 'w580-loopback', 'base_url': origin.base + '/synthetic-provider', 'protocol': 'openai'}
    queue = result_downloads.ResultDownloads(store.root, app)

    async def resolve_loopback(url, *_args, **_kwargs):
        # Bypass the private-IP rejection only for the exact URLs owned by this fixture.
        assert url in {origin.base + path for path in origin.routes}, url
        return url, {}, {}

    monkeypatch.setattr(core, 'ensure_public_generation_target', resolve_loopback)
    thread.start()
    try:
        yield SimpleNamespace(origin=origin, queue=queue, store=store, provider=provider, rd=result_downloads, app=app)
        assert all(r.method in ('GET', 'HEAD') and r.path in origin.routes for r in origin.requests)
    finally:
        origin.release_stall.set()
        for _, _, gate in origin.routes.values():
            if gate:
                gate.set()
        for gate in origin.range_gates.values():
            gate.set()
        origin.shutdown()
        origin.server_close()
        thread.join(timeout=3)
        store.close()


async def _checkpoint_580(f, bodies, *, modes=None, gates=None, hashes=None):
    label = 'w580-' + uuid.uuid4().hex
    project = f.store.create_project(label)['id']
    node_id, task_id = label + '-node', label + '-task'
    f.store.apply_mutations(project, [{'op': 'upsert_node', 'node':
        {'id': node_id, 'type': 'smart-image', 'images': []}}], base_revision=0)
    f.store.begin_image_generation(project, node_id, {'taskId': task_id, 'count': len(bodies),
        'providerId': f.provider['id']}, base_revision=1)
    history = {'id': 'generation-' + uuid.uuid4().hex, 'task_id': task_id, 'result_node_id': node_id,
               'created_at': round(time.time() * 1000), 'actual_provider_id': f.provider['id'],
               'actual_model': 'w580-model', 'outputs': [], 'prompt': label}
    candidates = []
    paths = []
    for index, body in enumerate(bodies):
        path = f'/{label}/{index}.png'
        paths.append(path)
        f.origin.routes[path] = (body, modes[index] if modes else 'range', gates[index] if gates else None)
        candidates.append({'type': 'url', 'value': f.origin.base + path, 'expected_bytes': len(body),
                           'sha256': hashes[index] if hashes else hashlib.sha256(body).hexdigest()})
    await f.queue.checkpoint(project, history, candidates, {'task_id': label + '-upstream'}, f.provider)
    receipt = f.queue.load(history['id'], project)
    return SimpleNamespace(project=project, history=history['id'], node=node_id, paths=paths,
                           item_ids=[i['id'] for i in receipt['items']],
                           output_ids=[i['output_id'] for i in receipt['items']], bodies=bodies)


def _canvas_result_580(f, run):
    canvas = f.store.canvas(run.project)
    history = next(h for h in canvas['history'] if h['id'] == run.history)
    node = next(n for n in canvas['nodes'] if n['id'] == run.node)
    return history, node


def _assert_archived_580(f, run, result):
    history, node = _canvas_result_580(f, run)
    assert result['status'] == history['status'] == 'succeeded'
    outputs = history['outputs']
    assert [o['output_id'] for o in outputs] == [o['output_id'] for o in node['images']] == run.output_ids
    assert [o['output_order'] for o in outputs] == list(range(len(run.bodies)))
    assert [o['asset_id'] for o in outputs] == [o['asset_id'] for o in node['images']]
    download = history['download']
    assert download['downloaded'] == download['total'] == len(run.bodies)
    assert [(i['id'], i['output_id'], i['status'], i['downloaded_bytes']) for i in download['items']] == [
        (item_id, output_id, 'succeeded', len(body))
        for item_id, output_id, body in zip(run.item_ids, run.output_ids, run.bodies, strict=True)]
    for body, output in zip(run.bodies, outputs, strict=True):
        record = f.store.media_record(run.project, output['asset_id'])
        saved = Path(record['path']).read_bytes()
        assert hashlib.sha256(saved).hexdigest() == hashlib.sha256(body).hexdigest()
        assert saved == body


async def _resume_580(f, run, timeout=14):
    return await asyncio.wait_for(f.queue.resume(run.project, run.history), timeout=timeout)


async def _wait_for_published_580(f, run, output_id):
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline:
        history, node = await asyncio.to_thread(_canvas_result_580, f, run)
        if any(o['output_id'] == output_id for o in history['outputs']):
            return history, node
        await asyncio.sleep(0.025)
    pytest.fail('Finished sibling was not published while the remaining requests were blocked')


def test_580_same_history_overlaps_four_and_publishes_out_of_order_without_losing_slots(retrieval_580):
    f = retrieval_580

    async def run_case():
        gates = [threading.Event() for _ in range(6)]
        run = await _checkpoint_580(f, [_png_580(i) for i in range(6)], gates=gates)
        worker = asyncio.create_task(_resume_580(f, run))
        history = node = None
        try:
            four_arrived = await asyncio.to_thread(f.origin.wait_for_active_580, 4)
            if four_arrived:
                assert not await asyncio.to_thread(f.origin.wait_for_active_580, 5, 0.25)
                index = max(run.paths.index(request.path) for request in f.origin.requests if request.method == 'GET')
                gates[index].set()
                history, node = await _wait_for_published_580(f, run, run.output_ids[index])
                saved = f.queue.load(run.history, run.project)
                assert [i['id'] for i in saved['items']] == run.item_ids
                assert [i['id'] for i in saved['items'] if i.get('output')] == [run.item_ids[index]]
        finally:
            for gate in gates:
                gate.set()
            result = await worker
        _assert_archived_580(f, run, result)
        assert four_arrived, f'Expected four overlapping downloads for one history, peak={f.origin.peak}'
        assert [o['output_order'] for o in history['outputs']] == [index]
        assert [o['output_id'] for o in node['images']] == [run.output_ids[index]]
        assert f.origin.peak == 4

    asyncio.run(run_case())


def test_580_host_connection_limit_is_shared_across_histories(retrieval_580, monkeypatch):
    f = retrieval_580
    cap = f.rd._HOST_CONNECTIONS
    queued = 0
    admit = f.rd._AsyncLimit.__aenter__

    async def count_host_queue(limit):
        nonlocal queued
        with f.rd._HOST_GUARD:
            host = limit is f.rd._HOST_LIMITS.get('127.0.0.1')
        if host:
            with f.origin.changed:
                queued += 1
                f.origin.changed.notify_all()
        try:
            await admit(limit)
        finally:
            if host:
                with f.origin.changed:
                    queued -= 1
                    f.origin.changed.notify_all()

    monkeypatch.setattr(f.rd._AsyncLimit, '__aenter__', count_host_queue)

    def settled(extra):
        # Runner load only delays this state (#679); the deadline guards a hang, it does not time the downloads.
        with f.origin.changed:
            f.origin.changed.wait_for(lambda: f.origin.active > cap or (f.origin.active == cap and queued >= extra), 60)
            return f.origin.active == cap and queued >= extra

    async def run_case():
        gate = threading.Event()
        runs = [await _checkpoint_580(f, [_png_580(4 * h + i) for i in range(4)], gates=[gate] * 4)
                for h in range(cap // 4 + 1)]
        extra = 4 * len(runs) - cap
        workers = asyncio.gather(*(_resume_580(f, run, timeout=120) for run in runs))
        held = []
        try:
            filled = await asyncio.to_thread(settled, extra)
            with f.origin.changed:
                held = [r.path for r in f.origin.requests if r.method == 'GET' and r.status is None]
            if filled:
                assert not await asyncio.to_thread(f.origin.wait_for_active_580, cap + 1, 0.5)
        finally:
            gate.set()
            results = await workers
        for run, result in zip(runs, results, strict=True):
            _assert_archived_580(f, run, result)
        assert filled, f'Expected {cap} held connections and {extra} queued results, peak={f.origin.peak}, queued={queued}'
        assert len(held) == cap
        assert len({h for h, run in enumerate(runs) if set(run.paths) & set(held)}) >= 2
        assert f.origin.peak == cap

    asyncio.run(run_case())


def test_692_result_clients_never_load_ca_roots_on_the_event_loop(retrieval_580, monkeypatch):
    # A CA parse per client cost 0.35-1.4 s on the loop and held every result's first request behind it.
    import ssl
    from app.services import image_transport
    f = retrieval_580
    loads = []
    original = ssl.SSLContext.load_verify_locations

    def record(self, *args, **kwargs):
        loads.append(threading.get_ident())
        return original(self, *args, **kwargs)

    monkeypatch.setattr(ssl.SSLContext, 'load_verify_locations', record)
    monkeypatch.setattr(image_transport, '_TLS_CONTEXTS', {})

    async def run_case():
        run = await _checkpoint_580(f, [_png_580(i) for i in range(4)])
        _assert_archived_580(f, run, await _resume_580(f, run))
        return threading.get_ident()

    loop_thread = asyncio.run(run_case())
    assert len(loads) == 1
    assert loads[0] != loop_thread


def test_580_large_result_uses_disjoint_conditional_ranges(retrieval_580):
    f = retrieval_580

    async def run_case():
        body = _png_580(large=True)
        run = await _checkpoint_580(f, [body])
        gate = f.origin.range_gates[run.paths[0]] = threading.Event()
        worker = asyncio.create_task(_resume_580(f, run))
        try:
            overlapped = await asyncio.to_thread(f.origin.wait_for_active_580, 2, ranges=True)
        finally:
            gate.set()
            result = await worker
        _assert_archived_580(f, run, result)
        segments = f.origin.ranged_580()
        assert 2 <= len(segments) <= f.rd.SEGMENT_COUNT, 'Eligible large result never used multiple bounded Range requests'
        assert overlapped, 'Segments were downloaded serially'
        assert all(r.span is not None and r.span[1] is not None and r.status == 206
                   and r.validator == '"w580-original"' for r in segments)
        spans = sorted(r.span for r in segments)
        assert spans[0][0] == 0 and spans[-1][1] == len(body) - 1
        assert all(end + 1 == next_start for (_, end), (next_start, _) in zip(spans, spans[1:]))

    asyncio.run(run_case())


@pytest.mark.parametrize(('mode', 'large'), [('no-range', True), ('weak-etag', True), ('range', False)])
def test_580_ineligible_results_use_a_single_whole_get(retrieval_580, mode, large):
    f = retrieval_580

    async def run_case():
        run = await _checkpoint_580(f, [_png_580(large=large)], modes=[mode])
        result = await _resume_580(f, run)
        _assert_archived_580(f, run, result)
        assert [r.range_header for r in f.origin.requests if r.method == 'GET'] == [None]

    asyncio.run(run_case())


@pytest.mark.parametrize('mode', ['segment-200', 'bad-content-range', 'changed-etag'])
def test_580_invalid_segment_discards_ranges_and_falls_back_to_whole_get(retrieval_580, mode):
    f = retrieval_580

    async def run_case():
        body = _png_580(large=True)
        run = await _checkpoint_580(f, [body], modes=[mode])
        result = await _resume_580(f, run)
        _assert_archived_580(f, run, result)
        rejected = [r for r in f.origin.ranged_580() if r.fault]
        assert len(rejected) == 1, 'Fixture never exercised segment validation'
        assert rejected[0].status == (200 if mode == 'segment-200' else 206)
        failure_index = f.origin.requests.index(rejected[0])
        assert any(r.method == 'GET' and r.range_header is None and r.status == 200 and r.sent == len(body)
                   for r in f.origin.requests[failure_index + 1:]), 'Rejected segment did not trigger a fresh whole GET'

    asyncio.run(run_case())


def test_580_stalled_segment_reconnects_conditionally_from_saved_offset(retrieval_580, monkeypatch):
    f = retrieval_580
    held_body = ContextVar('held_segment_body', default=None)
    consume = f.rd._ReadWindow.consume

    async def watch_body(window, response, path, offset, goal, progress, *, resumable):
        token = held_body.set((response, path, offset) if 'X-Fixture-Held-Body' in response.headers else None)
        try:
            return await consume(window, response, path, offset, goal, progress, resumable=resumable)
        finally:
            held_body.reset(token)

    class ReadClock:
        def __getattr__(self, name):
            return getattr(asyncio, name)

        @asynccontextmanager
        async def timeout_at(self, when):
            async with asyncio.timeout_at(when) as deadline:
                body = held_body.get()
                if body is not None:
                    response, path, offset = body
                    if response.num_bytes_downloaded == f.origin.stall_bytes:
                        assert path.stat().st_size == offset + f.origin.stall_bytes
                        # Expire only the held segment's next live read, after the prefix is on disk.
                        deadline.reschedule(asyncio.get_running_loop().time())
                yield deadline

    monkeypatch.setattr(f.rd._ReadWindow, 'consume', watch_body)
    monkeypatch.setattr(f.rd, 'asyncio', ReadClock())

    class NoFailedAttempt:
        def __getitem__(self, attempt):
            pytest.fail(f'Stall consumed outer retry attempt {attempt}')

    monkeypatch.setattr(f.rd, 'BACKOFF', NoFailedAttempt())

    async def run_case():
        body = _png_580(large=True)
        run = await _checkpoint_580(f, [body], modes=['stall'])
        result = await _resume_580(f, run)
        _assert_archived_580(f, run, result)
        segments = f.origin.ranged_580()
        stalled, = [r for r in segments if r.fault]
        start, end = stalled.span
        reconnect, = [r for r in segments if r.span == (start + f.origin.stall_bytes, end)]
        assert reconnect.if_range == stalled.if_range == '"w580-original"'
        assert reconnect.status == stalled.status == 206
        assert stalled.sent == f.origin.stall_bytes
        history, _ = _canvas_result_580(f, run)
        metrics = history['download']['items'][0]['transport_metrics']
        assert [(m['failure_class'], m['response_raw_entity_bytes']) for m in metrics
                if m['event'] == 'transport' and m['failure_phase'] == 'body'] == [
                    ('CancelledError', f.origin.stall_bytes)]
        assert not any(r.method == 'GET' and not r.range_header
                       for r in f.origin.requests[f.origin.requests.index(stalled) + 1:])

    asyncio.run(run_case())


def test_692_too_slow_without_proxy_keeps_segments_and_retrieve_resumes_them(retrieval_580, monkeypatch):
    f = retrieval_580
    from app.services import download_route
    monkeypatch.setattr(download_route, 'DIRECT_STALL_SECONDS', 1.0)

    async def run_case():
        body = _png_580(large=True)
        run = await _checkpoint_580(f, [body], modes=['stall'])
        failed = await _resume_580(f, run)
        item = f.queue.load(run.history, run.project)['items'][0]
        assert failed['status'] == 'download_failed' and item['status'] == 'failed', failed
        assert '下载过慢' in item['error'] and '不扣费' in item['error'], item['error']
        assert item['segments'] == 'v2' and item['segment_count'] == f.rd.SEGMENT_COUNT
        stalled, = [r for r in f.origin.ranged_580() if r.fault]
        assert stalled.sent == f.origin.stall_bytes
        f.origin.release_stall.set()
        seen = len(f.origin.requests)

        result = await _resume_580(f, run)
        _assert_archived_580(f, run, result)
        retried = [r for r in f.origin.requests[seen:] if r.method == 'GET']
        start, end = stalled.span
        assert [(r.span, r.status, r.if_range) for r in retried] == [
            ((start + f.origin.stall_bytes, end), 206, '"w580-original"')], [(r.span, r.status) for r in retried]

    asyncio.run(run_case())


@pytest.mark.parametrize('violation', ['wrong-sha256', 'over-limit'])
def test_580_retrieval_does_not_publish_invalid_result_bytes(retrieval_580, monkeypatch, violation):
    f = retrieval_580
    assert f.rd.MAX_BYTES == 1024 ** 3
    monkeypatch.setattr(f.rd, 'BACKOFF', (0, 0, 0))

    async def run_case():
        body = _png_580(large=violation == 'wrong-sha256')
        hashes = ['0' * 64] if violation == 'wrong-sha256' else None
        if violation == 'over-limit':
            monkeypatch.setattr(f.rd, 'MAX_BYTES', len(body) - 1)
        run = await _checkpoint_580(f, [body], hashes=hashes)
        result = await _resume_580(f, run)
        history, node = _canvas_result_580(f, run)
        assert result['status'] == history['status'] == 'download_failed'
        assert not history['outputs'] and not node['images']
        assert not f.store.list_media(run.project)

    asyncio.run(run_case())


def _history_http_client_580(f, monkeypatch):
    import httpx
    from fastapi import FastAPI
    from app.routers import api_project_library

    monkeypatch.setattr(api_project_library, '_app_main', f.app)
    monkeypatch.setattr(api_project_library, 'manager', f.app.manager)
    api = FastAPI()
    api.include_router(api_project_library.router)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url='http://127.0.0.1')


def test_580_browser_publishes_fast_link_before_slow_sibling_in_one_provider_response(retrieval_580, monkeypatch):
    from app import core
    from app.routers import api_project_library as api

    f = retrieval_580

    async def run_case():
        label = 'w580-' + uuid.uuid4().hex
        project = f.store.create_project(label)['id']
        node_id = label + '-node'
        f.store.apply_mutations(project, [{'op': 'upsert_node', 'node':
            {'id': node_id, 'type': 'smart-image', 'images': []}}], base_revision=0)
        bodies = [_png_580(24), _png_580(25)]
        paths = [f'/{label}/{index}.png' for index in range(len(bodies))]
        gate = threading.Event()
        f.origin.routes[paths[0]] = (bodies[0], 'no-range', gate)
        f.origin.routes[paths[1]] = (bodies[1], 'no-range', None)
        urls = [f.origin.base + path for path in paths]
        generate = AsyncMock(return_value=({'type': 'url', 'value': urls[0]},
            {'task_id': label + '-upstream', 'data': [{'url': url} for url in urls]}))
        provider = {**f.provider, 'image_models': ['w580-model']}
        route = SimpleNamespace(provider_id=provider['id'], provider_name=provider['id'],
            model='w580-model', reason='manual',
            to_dict=lambda: {'provider_id': provider['id'], 'model': 'w580-model'})
        f.app.load_api_providers = lambda: [provider]
        f.app.route_image_generation = lambda *_args, **_kwargs: route
        f.app.GLOBAL_LOOP = asyncio.get_running_loop()
        f.app.now_ms = lambda: round(time.time() * 1000)
        monkeypatch.setattr(api, 'get_api_provider', {provider['id']: provider}.get)
        monkeypatch.setattr(api, 'run_routed_image_candidate', generate)

        async with _history_http_client_580(f, monkeypatch) as client:
            client.headers['Origin'] = str(client.base_url).rstrip('/')
            endpoint = f'/api/project-library/{project}/image-generation-tasks'
            response = await client.post(endpoint, json={'prompt': label, 'result_node_id': node_id,
                'base_revision': 1, 'routing_mode': 'manual', 'provider_id': provider['id'],
                'model': route.model, 'n': 1, 'idempotency_key': label})
            assert response.status_code == 202, response.text
            task_id = response.json()['task_id']
            worker = core.PROJECT_IMAGE_GENERATION_FUTURES[task_id]
            try:
                try:
                    deadline = time.monotonic() + 7
                    while time.monotonic() < deadline:
                        canvas = await asyncio.to_thread(f.store.canvas, project)
                        history = next((h for h in canvas['history'] if h.get('task_id') == task_id), {})
                        node = next(n for n in canvas['nodes'] if n['id'] == node_id)
                        if history.get('outputs') and node.get('images'):
                            break
                        await asyncio.sleep(0.025)
                    else:
                        assert any(r.method == 'GET' and r.path == paths[0] and r.status is None
                                   for r in f.origin.requests), 'First link never reached its loopback gate'
                        pytest.fail('Second link was not published to both node and history while first was blocked')
                    second, = history['outputs']
                    visible, = node['images']
                    assert second['output_order'] == visible['output_order'] == 1
                    assert second['output_id'] == visible['output_id']
                    assert second['asset_id'] == visible['asset_id']
                    assert Path(f.store.media_record(project, second['asset_id'])['path']).read_bytes() == bodies[1]
                    assert not worker.done() and core.CANVAS_TASKS[task_id]['status'] == 'running'
                    assert any(r.method == 'GET' and r.path == paths[0] and r.status is None
                               for r in f.origin.requests)
                finally:
                    gate.set()
                    await asyncio.wait_for(worker, timeout=10)

                task = await client.get(f'{endpoint}/{task_id}', params={'recover': 0})
                assert task.status_code == 200 and task.json()['status'] == 'succeeded', task.text
                history, node = _canvas_result_580(f, SimpleNamespace(project=project, history=history['id'], node=node_id))
                assert history['status'] == 'succeeded'
                assert [o['output_order'] for o in history['outputs']] == [0, 1]
                assert [o['output_order'] for o in node['images']] == [0, 1]
                assert [o['output_id'] for o in history['outputs']] == [o['output_id'] for o in node['images']]
                assert history['outputs'][1]['output_id'] == second['output_id']
                assert [o['asset_id'] for o in history['outputs']] == [o['asset_id'] for o in node['images']]
                assert [Path(f.store.media_record(project, o['asset_id'])['path']).read_bytes()
                        for o in history['outputs']] == bodies
                generate.assert_awaited_once()
                assert sorted((r.path, r.method, r.range_header, r.status) for r in f.origin.requests) == [
                    (path, 'GET', None, 200) for path in paths]
            finally:
                core.CANVAS_TASKS.pop(task_id, None)

    asyncio.run(run_case())


async def _delete_history_580(f, run, client, *, with_media=False):
    queue_path = Path(f.store.image_result_download_queue_path(run.project, run.history))
    assert queue_path.is_file()
    revision = f.store.canvas(run.project)['revision']
    suffix = 'delete-with-media' if with_media else 'delete'
    response = await client.post(f'/api/project-library/{run.project}/history/{suffix}',
                                 json={'history_id': run.history, 'base_revision': revision})
    assert response.status_code == 200, response.text
    deleted = response.json()
    assert deleted['canvas']['revision'] > revision
    assert all(h['id'] != run.history for h in deleted['canvas']['history'])
    assert all(h['id'] != run.history for h in f.store.open_project(run.project)['canvas']['history'])
    assert not queue_path.exists(), 'Authoritative history deletion left an active retrieval sidecar'
    with pytest.raises(FileNotFoundError):
        f.queue.load(run.history, run.project)
    assert all(q['history_id'] != run.history for q in f.queue.project_queues(run.project))
    assert deleted.get('undo_id'), 'Retrieval history deletion must be undoable'
    assert f.origin.base not in response.text
    return deleted


async def _restore_history_580(f, run, client, deleted):
    response = await client.post(f'/api/project-library/{run.project}/history/restore',
                                 json={'undo_id': deleted['undo_id'],
                                       'base_revision': deleted['canvas']['revision']})
    assert response.status_code == 200, response.text
    assert f.origin.base not in response.text
    assert any(h['id'] == run.history for h in response.json()['canvas']['history'])


@pytest.mark.parametrize('with_media', [False, True], ids=['history-only', 'with-media'])
def test_580_history_delete_undo_retrieves_only_unfinished_slots(retrieval_580, monkeypatch, with_media):
    f = retrieval_580

    async def run_case():
        completed, unfinished = _png_580(21), _png_580(22)
        run = await _checkpoint_580(f, [completed, unfinished])
        await f.queue.resume(run.project, run.history, item_ids=[run.item_ids[0]])
        history, _ = _canvas_result_580(f, run)
        saved, = history['outputs']
        assert saved['output_id'] == run.output_ids[0]
        saved_id = saved['asset_id']
        saved_path = Path(f.store.media_record(run.project, saved_id)['path'])
        before = f.queue.load(run.history, run.project)
        assert [(r.method, r.path) for r in f.origin.requests if r.method == 'GET'] == [('GET', run.paths[0])]

        async with _history_http_client_580(f, monkeypatch) as client:
            deleted = await _delete_history_580(f, run, client, with_media=with_media)
            trashed = f.store.list_deleted_media(run.project)
            if with_media:
                assert [item['asset_id'] for item in deleted['deleted']] == [saved_id]
                assert [item['asset_id'] for item in trashed] == [saved_id]
                assert not saved_path.exists()
                trash = f.store.trash_media_preview_path(run.project, saved_id, view='original')
                assert trash['is_original']
                trash_path = Path(trash['path'])
                assert trash_path.read_bytes() == completed
            else:
                assert not trashed and saved_path.read_bytes() == completed

            requests_after_delete = list(f.origin.requests)
            await _restore_history_580(f, run, client, deleted)
            assert f.origin.requests == requests_after_delete, 'Restoring history issued network requests'
            restored = f.queue.load(run.history, run.project)
            assert restored['generation'] != before['generation']
            assert restored['upstream_task_id'] == before['upstream_task_id']
            assert [i['id'] for i in restored['items']] == run.item_ids
            incomplete = restored['items'][1]
            assert incomplete['output_id'] == run.output_ids[1]
            assert incomplete['url'] == before['items'][1]['url']
            completed_public, unfinished_public = f.queue.public(restored)['items']
            assert not completed_public['can_retrieve'] and unfinished_public['can_retrieve']

        # An explicit selection can still contain the old completed/trashed slot ID.
        result = await asyncio.wait_for(f.queue.resume(run.project, run.history, item_ids=run.item_ids), timeout=14)
        assert result['status'] == 'succeeded'
        history, _ = _canvas_result_580(f, run)
        expected_indexes = [1] if with_media else [0, 1]
        assert [o['output_order'] for o in history['outputs']] == expected_indexes
        assert [o['output_id'] for o in history['outputs']] == [run.output_ids[i] for i in expected_indexes]
        for output, index in zip(history['outputs'], expected_indexes, strict=True):
            live = f.store.media_record(run.project, output['asset_id'])
            assert Path(live['path']).read_bytes() == run.bodies[index]
        assert not Path(f.store.image_result_download_queue_path(run.project, run.history)).exists()
        assert [(r.method, r.path) for r in f.origin.requests if r.method == 'GET'] == [
            ('GET', run.paths[0]), ('GET', run.paths[1])]
        assert f.store.list_deleted_media(run.project) == trashed
        if with_media:
            assert trash_path.read_bytes() == completed
            assert not saved_path.exists()

    asyncio.run(run_case())


@pytest.mark.parametrize('late_body', ['interrupt-body', 'finish-late'])
def test_580_old_partial_transfer_cannot_publish_across_delete_and_restore(retrieval_580, monkeypatch, late_body):
    from firefly_projects import ProjectStoreError

    f = retrieval_580

    async def run_case():
        gate = threading.Event()
        body = _png_580(23, dimensions=(400, 400))
        run = await _checkpoint_580(f, [body], modes=[late_body], gates=[gate])
        before = f.queue.load(run.history, run.project)
        partial_path = Path(f.store.image_result_download_path(
            run.project, run.node, before['task_id'], run.history, before['generation'], run.item_ids[0]))
        out_of_date = asyncio.create_task(f.queue.resume(run.project, run.history))
        try:
            # The server's body gate remains closed after the old writer writes a real partial.
            async with asyncio.timeout(8):
                while not partial_path.exists() or partial_path.stat().st_size < f.origin.stall_bytes:
                    await asyncio.sleep(0.02)
            assert partial_path.read_bytes() == body[:f.origin.stall_bytes]
            assert not out_of_date.done()
            async with _history_http_client_580(f, monkeypatch) as client:
                deleted = await _delete_history_580(f, run, client)
                await _restore_history_580(f, run, client, deleted)
            restored = f.queue.load(run.history, run.project)
            assert restored['generation'] != before['generation']
            assert not restored['items'][0].get('output')
        finally:
            gate.set()
            try:
                await asyncio.wait_for(out_of_date, timeout=8)
            except (ProjectStoreError, FileNotFoundError, asyncio.CancelledError):
                # Fencing may be observed as a stale-ownership error or explicit cancellation.
                pass
        history, node = _canvas_result_580(f, run)
        assert not history['outputs'] and not node['images'] and not f.store.list_media(run.project)
        assert f.queue.load(run.history, run.project) == restored, 'Old writer changed the restored receipt'
        assert [r.path for r in f.origin.requests if r.method == 'GET'] == [run.paths[0]]

        offset = len(f.origin.requests)
        result = await _resume_580(f, run)
        _assert_archived_580(f, run, result)
        new_requests = [r for r in f.origin.requests[offset:] if r.method == 'GET']
        assert new_requests and all(r.path == run.paths[0] for r in new_requests)
        assert all(r.validator == '"w580-original"' for r in new_requests if r.range_header)

    asyncio.run(run_case())
