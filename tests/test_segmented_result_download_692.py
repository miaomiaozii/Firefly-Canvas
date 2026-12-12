"""#692: large results download as parallel Range segments, against a loopback origin only."""
import asyncio
import functools
import io
import random
import re
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler
from types import SimpleNamespace

import httpx
import pytest
from PIL import Image

from app.services import download_route
from app.services import result_downloads as rd
from firefly_projects import ProjectStoreError

from tests.quiet_server import QuietThreadingHTTPServer

_HOST = 'seg-692.test'
# im.runware.ai sends no ETag and a Last-Modified about a week later than its Date header.
_VALIDATORS = {
    'last-modified': ('Last-Modified', ('Wed, 16 Dec 2026 06:11:27 GMT', 'Wed, 16 Dec 2026 06:11:28 GMT')),
    'etag': ('ETag', ('"v692-0"', '"v692-1"')),
}


@functools.lru_cache(maxsize=2)
def _noise_png_692(seed):
    # Stored (level 0) noise keeps every version the same length, above the segment floor.
    raw = random.Random(seed).randbytes(1200 * 1200 * 3)
    data = io.BytesIO()
    Image.frombytes('RGB', (1200, 1200), raw).save(data, 'PNG', compress_level=0)
    return data.getvalue()


class _RangeHandler692(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *_args):
        pass

    def do_GET(self):
        origin = self.server
        match = re.fullmatch(r'bytes=(\d+)-(\d+)', self.headers.get('Range') or '')
        span = (int(match[1]), int(match[2])) if match else None
        with origin.changed:
            fault = origin.pick_fault_692(span)
            if fault and origin.fault == 'change':
                origin.version = 1
            record = SimpleNamespace(absolute=self.path.startswith('http://'), span=span,
                                     if_range=self.headers.get('If-Range'), status=None, sent=0, fault=fault)
            origin.requests.append(record)
            origin.active += 1
            if span:
                origin.arrived += 1
            origin.changed.notify_all()
            body = origin.bodies[origin.version]
            header, values = _VALIDATORS[origin.style]
            validator = values[origin.version]
        try:
            self._answer_692(origin, record, body, header, validator, fault)
        except OSError:
            pass
        finally:
            with origin.changed:
                origin.active -= 1
                origin.changed.notify_all()

    def _answer_692(self, origin, record, body, header, validator, fault):
        span, total = record.span, len(body)
        matches = origin.sloppy or record.if_range in (None, validator)
        ranged = bool(span and origin.ranges and matches and not (fault and origin.fault == 'segment-200'))
        payload = body[span[0]:span[1] + 1] if ranged else body
        if fault and origin.fault == 'corrupt':
            payload = bytearray(payload)
            payload[len(payload) // 2] ^= 0xFF
            payload = bytes(payload)
        record.status = 206 if ranged else 200
        self.send_response(record.status)
        self.send_header('Content-Type', 'image/png')
        self.send_header(header, validator)
        if origin.ranges:
            self.send_header('Accept-Ranges', 'bytes')
        if ranged:
            claimed = total + 1 if fault and origin.fault == 'bad-total' else total
            self.send_header('Content-Range', f'bytes {span[0]}-{span[1]}/{claimed}')
        if fault and origin.fault == 'overlong':
            # Close-delimited body that runs past its Content-Range.
            payload += b'\0' * 1024
            self.close_connection = True
        else:
            self.send_header('Content-Length', str(len(payload)))
        self.end_headers()
        half = len(payload) // 2
        if fault and origin.fault in ('drop-once', 'drop-always'):
            self.wfile.write(payload[:half])
            self.wfile.flush()
            record.sent = half
            self.close_connection = True
            return
        held = origin.hold is not None and not (record.absolute and origin.proxy_unheld)
        if ranged and (held or origin.barrier):
            if origin.barrier:
                with origin.changed:
                    origin.changed.wait_for(lambda: origin.arrived >= origin.barrier, 3)
            self.wfile.write(payload[:half])
            self.wfile.flush()
            record.sent = half
            if held:
                origin.hold.wait(10)
            else:
                # Long enough for the throttled progress snapshot to see every segment's first half.
                time.sleep(0.6)
            self.wfile.write(payload[half:])
            record.sent = len(payload)
            return
        if origin.rate and not record.absolute:
            self._pace_692(origin, record, payload)
            return
        self.wfile.write(payload)
        record.sent = len(payload)

    def _pace_692(self, origin, record, payload):
        # One budget shared by every direct connection, like a slow line; the proxy route is not throttled.
        for start in range(0, len(payload), 4096):
            chunk = payload[start:start + 4096]
            with origin.changed:
                now = time.monotonic()
                due = max(now, origin.paced_until)
                origin.paced_until = due + len(chunk) / origin.rate
            # 共用预算会把 due 推到好几百毫秒后；用 closing 等，收尾时不必等它睡完（#755）。
            if origin.closing.wait(due - now):
                return
            self.wfile.write(chunk)
            record.sent += len(chunk)


class _Origin692(QuietThreadingHTTPServer):

    def __init__(self):
        super().__init__(('127.0.0.1', 0), _RangeHandler692)
        port = self.server_address[1]
        assert port != 3000
        self.url = f'http://{_HOST}:{port}/result.png'
        self.proxy_url = f'http://127.0.0.1:{port}'
        self.changed = threading.Condition()
        self.bodies = (_noise_png_692(0), _noise_png_692(1))
        assert len(self.bodies[0]) == len(self.bodies[1]) >= 4 * 1024 * 1024
        self.style, self.ranges, self.sloppy = 'last-modified', True, False
        self.fault, self.target, self.faulted, self.version = None, None, False, 0
        self.hold, self.barrier, self.proxy_unheld = None, 0, False
        self.rate, self.paced_until = 0, 0.0
        self.requests, self.resolved = [], []
        self.active = self.arrived = 0

        async def resolve(url):
            # Stand-in for the public-address check: pin the fixture host to this loopback origin.
            self.resolved.append(url)
            return url.replace(f'{_HOST}:{port}', f'127.0.0.1:{port}'), {'host': f'{_HOST}:{port}'}, {}

        self.resolve = resolve

    def pick_fault_692(self, span):
        total = len(self.bodies[0])
        if not self.fault or span is None or span[0] == 0 or span[1] == total - 1:
            return False
        if self.target is None:
            self.target = span
        if span[1] != self.target[1] or (self.faulted and self.fault != 'drop-always'):
            return False
        self.faulted = True
        return True

    def ranged_692(self):
        return [r for r in self.requests if r.span]

    def whole_after_fault_692(self):
        fault = next(i for i, r in enumerate(self.requests) if r.fault)
        return [r for r in self.requests[fault + 1:] if r.span is None and r.status == 200
                and r.sent == len(self.bodies[self.version])]


@pytest.fixture
def seg692(monkeypatch):
    monkeypatch.setattr(rd, '_SEGMENT_RETRY_DELAY', 0)
    origin = _Origin692()
    thread = threading.Thread(target=origin.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
    thread.start()
    try:
        yield origin
    finally:
        if origin.hold is not None:
            origin.hold.set()
        origin.stop()
        thread.join(timeout=3)


def _fetch_692(origin, path, state=None, saves=None):
    state = {} if state is None else state

    def save():
        if saves is not None:
            saves.append(state.get('downloaded_bytes'))

    asyncio.run(rd.stream_result(origin.url, path, state, save, resolve=origin.resolve))
    return state


def _assert_layout_692(origin, ranged):
    total = len(origin.bodies[0])
    spans = sorted(r.span for r in ranged)
    assert len(spans) == getattr(rd, 'SEGMENT_COUNT', None) == 8, spans
    assert spans[0][0] == 0 and spans[-1][1] == total - 1
    assert all(end + 1 == start for (_, end), (start, _) in zip(spans, spans[1:]))


@pytest.mark.parametrize('style', ['last-modified', 'etag'])
def test_692_large_result_runs_eight_overlapping_segments_with_merged_progress(seg692, tmp_path, style):
    seg692.style, seg692.barrier = style, 8
    path, saves = tmp_path / 'result.png', []
    _fetch_692(seg692, path, saves=saves)

    body = seg692.bodies[0]
    assert path.read_bytes() == body
    ranged = seg692.ranged_692()
    _assert_layout_692(seg692, ranged)
    assert all(r.status == 206 and r.if_range == _VALIDATORS[style][1][0] for r in ranged)
    assert seg692.arrived >= 8 and len([r for r in seg692.requests if r.span is None]) == 1
    # One saved snapshot holds more bytes than any single segment: progress sums the segments.
    assert any(len(body) // 8 < (value or 0) < len(body) for value in saves), saves
    assert saves[-1] == len(body)


def test_692_origin_without_range_support_uses_one_whole_get(seg692, tmp_path):
    seg692.ranges = False
    path = tmp_path / 'result.png'
    _fetch_692(seg692, path)
    assert path.read_bytes() == seg692.bodies[0]
    assert [(r.span, r.status) for r in seg692.requests] == [(None, 200)]


def test_692_dropped_segment_retries_only_itself_from_its_offset(seg692, tmp_path):
    seg692.fault = 'drop-once'
    path = tmp_path / 'result.png'
    _fetch_692(seg692, path)

    assert path.read_bytes() == seg692.bodies[0]
    ranged = seg692.ranged_692()
    dropped, = [r for r in ranged if r.fault]
    retry, = [r for r in ranged if r.span[1] == dropped.span[1] and not r.fault]
    assert dropped.span[0] < retry.span[0] <= dropped.span[0] + dropped.sent
    assert retry.status == 206 and retry.if_range == dropped.if_range
    assert len(ranged) == 9 and len([r for r in seg692.requests if r.span is None]) == 1


def test_692_segment_that_keeps_dropping_falls_back_to_a_fresh_whole_get(seg692, tmp_path):
    seg692.fault = 'drop-always'
    path = tmp_path / 'result.png'
    _fetch_692(seg692, path)

    assert path.read_bytes() == seg692.bodies[0]
    attempts = [r for r in seg692.ranged_692() if r.fault]
    assert len(attempts) == 1 + getattr(rd, 'SEGMENT_RETRIES', -1)
    assert seg692.whole_after_fault_692(), 'exhausted segment retries never restarted as one whole GET'


def test_692_segment_answering_full_200_is_never_spliced(seg692, tmp_path):
    seg692.fault = 'segment-200'
    path = tmp_path / 'result.png'
    _fetch_692(seg692, path)

    assert path.read_bytes() == seg692.bodies[0]
    rejected, = [r for r in seg692.ranged_692() if r.fault]
    assert rejected.status == 200
    assert len([r for r in seg692.ranged_692() if r.span[1] == rejected.span[1]]) == 1, 'a 200 is not retried'
    assert seg692.whole_after_fault_692()


@pytest.mark.parametrize('fault', ['bad-total', 'overlong'])
def test_692_segment_length_mismatch_falls_back_to_whole_get(seg692, tmp_path, fault):
    seg692.fault = fault
    path = tmp_path / 'result.png'
    _fetch_692(seg692, path)

    assert path.read_bytes() == seg692.bodies[0]
    assert len([r for r in seg692.ranged_692() if r.fault]) == 1
    assert seg692.whole_after_fault_692()


@pytest.mark.parametrize(('style', 'sloppy'), [('etag', False), ('etag', True), ('last-modified', True)],
                         ids=['etag-200', 'etag-206', 'last-modified-206'])
def test_692_changed_representation_is_never_spliced(seg692, tmp_path, style, sloppy):
    """The object changes mid-download; a sloppy origin even answers 206 for the stale validator."""
    seg692.style, seg692.sloppy, seg692.fault = style, sloppy, 'change'
    path = tmp_path / 'result.png'
    _fetch_692(seg692, path)

    assert path.read_bytes() == seg692.bodies[1]
    changed, = [r for r in seg692.ranged_692() if r.fault]
    assert changed.status == (206 if sloppy else 200)
    assert seg692.whole_after_fault_692()


def test_692_joined_file_that_fails_to_decode_falls_back_to_whole_get(seg692, tmp_path):
    seg692.fault = 'corrupt'
    path = tmp_path / 'result.png'
    _fetch_692(seg692, path)

    assert path.read_bytes() == seg692.bodies[0]
    corrupt, = [r for r in seg692.ranged_692() if r.fault]
    assert corrupt.status == 206 and corrupt.sent == corrupt.span[1] - corrupt.span[0] + 1
    assert seg692.whole_after_fault_692(), 'an undecodable joined file must restart as one whole GET'
    assert not list(tmp_path.glob('result.png.*'))


def test_692_cancel_stops_every_segment_and_keeps_parts_resumable(seg692, tmp_path):
    seg692.hold = threading.Event()
    path, state = tmp_path / 'result.png', {}
    total = len(seg692.bodies[0])

    def parts_on_disk():
        return sum(p.stat().st_size for p in tmp_path.glob('result.png.segment-*'))

    async def cancel_mid_transfer():
        task = asyncio.create_task(rd.stream_result(seg692.url, path, state, lambda: None, resolve=seg692.resolve))
        deadline = time.monotonic() + 8
        while parts_on_disk() < total * 7 // 16 and time.monotonic() < deadline:
            await asyncio.sleep(0.02)
        assert parts_on_disk() >= total * 7 // 16, 'segments never reached the held halfway point'
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]

    asyncio.run(cancel_mid_transfer())
    assert not path.exists() or path.stat().st_size == 0
    assert not list(tmp_path.glob('result.png.joining'))
    assert state.get('segments') and parts_on_disk() >= total * 7 // 16
    held = len(seg692.requests)
    seg692.hold.set()
    seg692.hold = None

    _fetch_692(seg692, path, state)
    assert path.read_bytes() == seg692.bodies[0]
    starts = {r.span[0] for r in seg692.requests[:held] if r.span}
    resumed = seg692.requests[held:]
    assert resumed and all(r.span and r.span[0] not in starts and r.status == 206 for r in resumed)


def test_692_segments_also_run_on_the_proxy_route(seg692, tmp_path, monkeypatch):
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        closed = probe.getsockname()[1]
    seg692.url = f'http://{_HOST}:{closed}/result.png'

    async def resolve(url):
        seg692.resolved.append(url)
        return url.replace(_HOST, '127.0.0.1'), {'host': f'{_HOST}:{closed}'}, {}

    seg692.resolve = resolve
    monkeypatch.setattr(download_route, 'proxy_for', lambda url: seg692.proxy_url)
    path = tmp_path / 'result.png'
    _fetch_692(seg692, path)

    assert path.read_bytes() == seg692.bodies[0]
    assert seg692.requests and all(r.absolute for r in seg692.requests), 'every request must go through the proxy'
    _assert_layout_692(seg692, seg692.ranged_692())


def test_692_proxy_fallback_resumes_the_stalled_direct_segments(seg692, tmp_path, monkeypatch):
    seg692.hold, seg692.proxy_unheld = threading.Event(), True
    monkeypatch.setattr(download_route, 'DIRECT_STALL_SECONDS', 1.0)
    asked = []
    monkeypatch.setattr(download_route, 'proxy_for', lambda url: asked.append(url) or seg692.proxy_url)
    path = tmp_path / 'result.png'
    _fetch_692(seg692, path)

    assert path.read_bytes() == seg692.bodies[0]
    assert asked == [seg692.url]
    direct = [r for r in seg692.requests if not r.absolute and r.span]
    proxied = [r for r in seg692.requests if r.absolute]
    _assert_layout_692(seg692, direct)
    assert all(r.span and r.status == 206 for r in proxied), 'the proxy route must not restart as a whole GET'
    started = {end: start for start, end in (r.span for r in direct)}
    assert len(proxied) == 8 and all(r.span[0] > started[r.span[1]] for r in proxied)


def _direct_and_proxied_692(origin):
    return ([r for r in origin.requests if not r.absolute], [r for r in origin.requests if r.absolute])


def test_692_slow_direct_switches_to_the_proxy_by_eta_and_keeps_its_segments(seg692, tmp_path, monkeypatch):
    seg692.rate = 30 * 1024
    asked = []
    monkeypatch.setattr(download_route, 'proxy_for', lambda url: asked.append(time.monotonic()) or seg692.proxy_url)
    path = tmp_path / 'result.png'
    started = time.monotonic()
    asyncio.run(asyncio.wait_for(
        rd.stream_result(seg692.url, path, {}, lambda: None, resolve=seg692.resolve), 30))
    elapsed = time.monotonic() - started

    assert path.read_bytes() == seg692.bodies[0]
    assert len(asked) == 1 and 9 <= asked[0] - started <= 14, [t - started for t in asked]
    assert elapsed < 20, elapsed
    direct, proxied = _direct_and_proxied_692(seg692)
    _assert_layout_692(seg692, [r for r in direct if r.span])
    assert len(proxied) == 8 and all(r.span and r.status == 206 for r in proxied)
    started_at = {end: start for start, end in (r.span for r in direct if r.span)}
    resumed = [r.span[0] - started_at[r.span[1]] for r in proxied]
    assert all(offset >= 0 for offset in resumed) and sum(resumed) >= 200 * 1024, resumed


@pytest.mark.parametrize('case', ['no-proxy', 'eta-within-limit'])
def test_692_slow_direct_stays_direct_without_a_proxy_or_within_the_eta_limit(seg692, tmp_path, monkeypatch, case):
    seg692.rate = 30 * 1024
    monkeypatch.setattr(download_route, 'DIRECT_ETA_AFTER_SECONDS', 1.0)
    if case == 'eta-within-limit':
        monkeypatch.setattr(download_route, 'DIRECT_ETA_LIMIT_SECONDS', 600.0)
    asked = []
    proxy = seg692.proxy_url if case == 'eta-within-limit' else None
    monkeypatch.setattr(download_route, 'proxy_for', lambda url: asked.append(url) or proxy)

    async def run():
        task = asyncio.create_task(rd.stream_result(seg692.url, tmp_path / 'result.png', {}, lambda: None,
                                                    resolve=seg692.resolve))
        await asyncio.sleep(3.5)
        assert not task.done()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())
    direct, proxied = _direct_and_proxied_692(seg692)
    assert direct and not proxied
    if case == 'no-proxy':
        assert len(asked) >= 2, 'the ETA check never looked for a system proxy'
    else:
        assert asked == []


@pytest.mark.parametrize('route', ['result-queue', 'generation-asset'])
def test_692_eta_switch_also_covers_a_single_stream(seg692, tmp_path, monkeypatch, route):
    seg692.ranges, seg692.rate = False, 30 * 1024
    monkeypatch.setattr(download_route, 'DIRECT_ETA_AFTER_SECONDS', 1.0)
    asked = []
    monkeypatch.setattr(download_route, 'proxy_for', lambda url: asked.append(url) or seg692.proxy_url)
    path = tmp_path / 'result.png'
    if route == 'result-queue':
        download = rd.stream_result(seg692.url, path, {}, lambda: None, resolve=seg692.resolve)
    else:
        from app.services import generation
        monkeypatch.setattr(generation, 'ensure_public_generation_target', seg692.resolve)
        download = generation._download_generation_asset(
            seg692.url, path, httpx.Timeout(connect=5, read=90, write=5, pool=5))
    asyncio.run(asyncio.wait_for(download, 15))

    assert path.read_bytes() == seg692.bodies[0]
    assert asked == [seg692.url]
    direct, proxied = _direct_and_proxied_692(seg692)
    assert [r.span for r in direct] == [None] and [r.span for r in proxied] == [None]


def test_692_whole_get_after_a_rejected_join_is_watched_again(monkeypatch):
    monkeypatch.setattr(download_route, 'DIRECT_STALL_SECONDS', 0.3)
    monkeypatch.setattr(download_route, 'proxy_for', lambda url: 'http://proxy.seg-692.test')

    async def direct():
        download_route.request_started()
        download_route.transfer_finished()
        # The joined file failed to decode; the fresh whole GET then receives nothing.
        download_route.request_started()
        await asyncio.sleep(5)
        return 'direct'

    async def via_proxy(proxy):
        return proxy

    routed = asyncio.run(asyncio.wait_for(
        download_route.direct_then_proxy('https://seg-692.test/r.png', direct, via_proxy), 3))
    assert routed == 'http://proxy.seg-692.test'


def test_692_png_with_a_broken_chunk_checksum_is_an_invalid_image(tmp_path):
    from app.core import validate_generated_image
    broken = bytearray(_noise_png_692(0))
    broken[len(broken) // 2] ^= 0xFF
    path = tmp_path / 'broken.png'
    path.write_bytes(bytes(broken))
    with pytest.raises(ProjectStoreError):
        validate_generated_image(path)
