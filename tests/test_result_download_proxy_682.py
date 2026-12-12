"""#682: a stalled direct result download falls back once to the system proxy, and a slot the
provider already completed stays "retrieve again, no charge" instead of "may have been charged"."""
import asyncio
import io
import os
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import httpx
import pytest
from PIL import Image

import main
from app import core
from app.services import download_route, generation
from app.services import result_downloads as rd
from firefly_projects import ProjectStore, ProjectStoreError
from tests.test_soon_async_edits_590 import _ASSET_IP, _ASSET_PATH, soon_edits_590  # noqa: F401
from tests.test_soon_h3_fal_585 import _RESULT, _STATUS, _submit_browser, h3_fal_585  # noqa: F401
from tests.quiet_server import QuietThreadingHTTPServer
from tests.test_soon_runware_nb3_680 import _nb3_submit, _set_agent_nb3, nb3_680  # noqa: F401

_PAYLOAD = os.urandom(96 * 1024)
_HOST = 'slow-682.test'
_UNKNOWN = '可能已扣费'
_ASSET = httpx.URL(f'https://{_ASSET_IP}{_ASSET_PATH}')


class _Trickle(BaseHTTPRequestHandler):
    """Origin that sends about 2 KB/s, like the measured direct route to v3b.fal.media."""

    def do_GET(self):
        self.server.hits.append(self.path)
        self.send_response(200)
        self.send_header('Content-Type', 'image/png')
        self.send_header('Content-Length', str(len(_PAYLOAD)))
        self.end_headers()
        try:
            for offset in range(0, len(_PAYLOAD), 512):
                if self.server.stop.is_set():
                    return
                self.wfile.write(_PAYLOAD[offset:offset + 512])
                self.wfile.flush()
                time.sleep(0.25)
        except OSError:
            pass

    def log_message(self, *_args):
        pass


class _ProxyStub(BaseHTTPRequestHandler):
    """Forward proxy stub: answers absolute-form GETs at full speed and records them."""

    def do_GET(self):
        self.server.hits.append(self.path)
        self.send_response(200)
        self.send_header('Content-Type', 'image/png')
        self.send_header('Content-Length', str(len(_PAYLOAD)))
        self.end_headers()
        self.wfile.write(_PAYLOAD)

    def log_message(self, *_args):
        pass


def _serve(handler):
    server = QuietThreadingHTTPServer(('127.0.0.1', 0), handler)
    server.hits, server.stop = [], threading.Event()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@pytest.fixture(name="wire")
def r682_proxy_wire(monkeypatch):
    origin, proxy = _serve(_Trickle), _serve(_ProxyStub)
    monkeypatch.setattr(download_route, 'DIRECT_STALL_SECONDS', 1.0)
    monkeypatch.setattr(download_route, 'DIRECT_STALL_BYTES', 32 * 1024)
    port = origin.server_address[1]
    wire = type('Wire', (), {})()
    wire.origin, wire.proxy = origin, proxy
    wire.url = f'http://{_HOST}:{port}/result.png'
    wire.proxy_url = f'http://127.0.0.1:{proxy.server_address[1]}'
    wire.resolved = []

    async def resolve(url):
        # Stand-in for the public-IP check: pin the fixture host to the local origin.
        wire.resolved.append(url)
        return url.replace(f'{_HOST}:{port}', f'127.0.0.1:{port}'), {'host': f'{_HOST}:{port}'}, {}

    wire.resolve = resolve
    try:
        yield wire
    finally:
        for server in (origin, proxy):
            server.stop.set()
            server.shutdown()
            server.server_close()


def _use_proxy(monkeypatch, wire):
    monkeypatch.setattr(download_route, 'proxy_for', lambda url: wire.proxy_url)


def _route_a(monkeypatch, resolve):
    monkeypatch.setattr(generation, 'ensure_public_generation_target', resolve)


async def _r682_download(route, wire, path, resolve=None):
    resolve = resolve or wire.resolve
    if route == 'result-queue':
        await rd.stream_result(wire.url, path, {}, lambda: None, resolve=resolve)
    else:
        await generation._download_generation_asset(wire.url, path, httpx.Timeout(connect=5, read=90, write=5, pool=5))


ROUTES = pytest.mark.parametrize('route', ['result-queue', 'generation-asset'])


@ROUTES
def test_682_stalled_direct_download_retries_once_through_proxy(wire, monkeypatch, tmp_path, route):
    _use_proxy(monkeypatch, wire)
    _route_a(monkeypatch, wire.resolve)
    path = tmp_path / 'result.png'
    started = time.monotonic()
    asyncio.run(_r682_download(route, wire, path))
    elapsed = time.monotonic() - started

    assert path.read_bytes() == _PAYLOAD
    assert wire.origin.hits and wire.proxy.hits == [wire.url], 'the proxy must see the original host, once'
    # The 30-minute task deadline is never approached: the fallback starts after one stall window.
    assert elapsed < 10, elapsed
    assert len(wire.resolved) == 2, 'the proxy route still runs the public-address check first'


@ROUTES
def test_682_unreachable_direct_origin_retries_through_proxy(wire, monkeypatch, tmp_path, route):
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        closed = probe.getsockname()[1]
    wire.url = f'http://{_HOST}:{closed}/result.png'

    async def resolve(url):
        wire.resolved.append(url)
        return url.replace(_HOST, '127.0.0.1'), {'host': f'{_HOST}:{closed}'}, {}

    _use_proxy(monkeypatch, wire)
    _route_a(monkeypatch, resolve)
    path = tmp_path / 'result.png'
    asyncio.run(_r682_download(route, wire, path, resolve))
    assert path.read_bytes() == _PAYLOAD
    assert wire.proxy.hits == [wire.url]


@ROUTES
def test_682_stalled_direct_download_without_proxy_fails_fast_as_retrievable(wire, monkeypatch, tmp_path, route):
    _route_a(monkeypatch, wire.resolve)
    path = tmp_path / 'result.png'
    started = time.monotonic()
    with pytest.raises(download_route.DownloadTooSlow) as raised:
        asyncio.run(_r682_download(route, wire, path))
    elapsed = time.monotonic() - started

    message = str(raised.value)
    assert '可重新取回' in message and '不扣费' in message and _UNKNOWN not in message
    assert elapsed < 10, elapsed
    assert wire.origin.hits and not wire.proxy.hits


def _private_dns(monkeypatch):
    async def private(hostname, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('10.0.0.8', port))]

    monkeypatch.setattr(core, '_resolve_generation_host', private)


@ROUTES
@pytest.mark.parametrize('proxy', [False, True], ids=['no-proxy', 'proxy'])
def test_682_private_address_is_rejected_with_or_without_proxy(wire, monkeypatch, tmp_path, route, proxy):
    if proxy:
        _use_proxy(monkeypatch, wire)
    _private_dns(monkeypatch)
    _route_a(monkeypatch, core.ensure_public_generation_target)
    with pytest.raises(ProjectStoreError, match='私有网络'):
        asyncio.run(_r682_download(route, wire, tmp_path / 'result.png', core.ensure_public_generation_target))
    assert not wire.origin.hits and not wire.proxy.hits


@ROUTES
def test_682_proxy_route_rechecks_the_address_before_connecting(wire, monkeypatch, tmp_path, route):
    """A host that turns private after the direct attempt stalled never reaches the proxy."""
    _use_proxy(monkeypatch, wire)
    _private_dns(monkeypatch)

    async def resolve(url):
        if not wire.resolved:
            return await wire.resolve(url)
        return await core.ensure_public_generation_target(url)

    _route_a(monkeypatch, resolve)
    with pytest.raises(ProjectStoreError, match='私有网络'):
        asyncio.run(_r682_download(route, wire, tmp_path / 'result.png', resolve))
    assert wire.origin.hits and not wire.proxy.hits


# ---- Soon H3 slots the provider already completed (#682) -------------------------------------------------


def _r682_noise_png():
    buffer = io.BytesIO()
    Image.frombytes('RGB', (96, 96), os.urandom(96 * 96 * 3)).save(buffer, 'PNG')
    return buffer.getvalue()


class _SlowAsset(httpx.AsyncByteStream):
    def __init__(self, payload):
        self.payload = payload

    async def __aiter__(self):
        for offset in range(0, len(self.payload), 256):
            yield self.payload[offset:offset + 256]
            await asyncio.sleep(0.25)


def _r682_asset(h, mode):
    """Swap the result CDN behaviour: 'slow' trickles, 'fast' serves the original."""
    h.asset_mode = mode
    if getattr(h, '_asset_wrapped', False):
        return
    inner = h.receive

    async def receive(request):
        if request.url == _ASSET and h.asset_mode == 'slow':
            h.calls.append((request.method, request.url))
            return httpx.Response(200, stream=_SlowAsset(h.output), headers={
                'content-type': 'image/png', 'content-length': str(len(h.output))})
        if request.url == _RESULT and getattr(h, 'result_unavailable', False):
            h.calls.append((request.method, request.url))
            return httpx.Response(503, json={'detail': 'result endpoint unavailable'})
        return await inner(request)

    h.receive = receive
    h._asset_wrapped = True


def _wait(h, statuses=('succeeded', 'failed', 'timeout', 'cancelled', 'download_failed')):
    deadline = time.monotonic() + 15
    while True:
        task = h.read_browser_task()
        if task['status'] in statuses:
            return task
        assert time.monotonic() < deadline, (task, h.calls)
        time.sleep(0.02)


def _pending_receipt(h):
    with h.reopen() as reader:
        node = reader.find_canvas_node(h.pid, 'result')
    pending, = [item for item in node.get('pendingTasks') or [] if item.get('taskId') == h.task_id]
    return pending['provider_task']


def _poll_files(h):
    return sorted((Path(h.store.root) / h.pid / 'private-image-polls').glob('*.json'))


def _restart(h):
    h.forget_browser_worker()
    h.store.close()
    h.store = ProjectStore(h.store.root, snapshot_delay=0)
    h.monkeypatch.setattr(main, 'FIREFLY_PROJECT_STORE', h.store)


def _die_before_result_queue(h):
    """Simulate a service exit after the provider returned its result URL, before any download."""
    real = rd.ResultDownloads.checkpoint
    state = {'died': False}

    async def checkpoint(self, *args, **kwargs):
        if not state['died']:
            state['died'] = True
            raise asyncio.CancelledError
        return await real(self, *args, **kwargs)

    h.monkeypatch.setattr(rd.ResultDownloads, 'checkpoint', checkpoint)


@pytest.fixture
def h3(h3_fal_585, monkeypatch):
    h = h3_fal_585
    h.output = _r682_noise_png()
    monkeypatch.setattr(download_route, 'DIRECT_STALL_SECONDS', 0.5)
    monkeypatch.setattr(download_route, 'DIRECT_STALL_BYTES', 64 * 1024)
    _r682_asset(h, 'fast')
    return h


def test_682_completed_h3_download_stall_is_retrievable_not_unknown(h3):
    h = h3
    _r682_asset(h, 'slow')
    assert _submit_browser(h).status_code == 202
    started = time.monotonic()
    task = _wait(h)

    assert time.monotonic() - started < 10
    assert task['status'] == 'download_failed', task
    assert not task.get('submission_unknown')
    assert '可重新取回' in task['error'] and '不扣费' in task['error'] and _UNKNOWN not in task['error']
    assert _poll_files(h), 'the paid receipt must survive a failed download'
    assert _pending_receipt(h)['slots']['0'].get('completed') is True
    assert len(h.posts) == 1

    _r682_asset(h, 'fast')
    history_id = task['download']['history_id']
    response = h.client.post(f'/api/project-library/{h.pid}/image-result-downloads/{history_id}/redownload')
    assert response.status_code == 200, response.text
    h.assert_archived(_wait(h))
    assert len(h.posts) == 1 and all(method == 'GET' for method, _ in h.calls[1:])


def test_682_restart_after_completed_retrieves_without_waiting_for_expired_deadline(h3):
    h = h3
    h.monkeypatch.setattr(generation, 'RESPONSES_POLL_MAX_SECONDS', 1.0)
    _die_before_result_queue(h)
    assert _submit_browser(h).status_code == 202
    _restart(h)
    assert _pending_receipt(h)['slots']['0'].get('completed') is True
    time.sleep(1.1)  # the original poll deadline has passed

    h.read_browser_task(recover=True)
    h.assert_archived(_wait(h))
    assert len(h.posts) == 1
    assert h.calls[-3:] == [('GET', _STATUS), ('GET', _RESULT), ('GET', _ASSET)]


def test_682_restart_retrieval_failure_after_completed_keeps_receipt_without_charge_warning(h3):
    h = h3
    h.monkeypatch.setattr(generation, 'RESPONSES_POLL_MAX_SECONDS', 1.0)
    _die_before_result_queue(h)
    assert _submit_browser(h).status_code == 202
    _restart(h)
    time.sleep(1.1)
    h.result_unavailable = True

    h.read_browser_task(recover=True)
    task = _wait(h)
    assert task['status'] == 'failed', task
    assert task['submission_unknown'] is False and task['can_recover'] is True
    assert '可重新取回' in task['error'] and '不扣费' in task['error'] and _UNKNOWN not in task['error']
    record = task['result']['history_record']
    assert record['submission_unknown'] is False and record['bound_image_poll'] is True
    assert record['image_poll']['slots']['0']['completed'] is True
    assert _poll_files(h)

    h.result_unavailable = False
    response = h.client.get(f'/api/project-library/{h.pid}/image-generation-tasks/{h.task_id}?recover=1')
    assert response.status_code == 200, response.text
    recovered = response.json()
    assert recovered['status'] == 'succeeded', (recovered.get('recover'), h.calls[-4:])
    h.assert_archived(recovered)
    assert len(h.posts) == 1


def test_682_restart_before_completion_keeps_the_unknown_rule(h3):
    h = h3
    h.monkeypatch.setattr(generation, 'RESPONSES_POLL_MAX_SECONDS', 1.0)
    h.interrupt = True
    assert _submit_browser(h).status_code == 202
    _restart(h)
    assert 'completed' not in _pending_receipt(h)['slots']['0']
    time.sleep(1.1)

    h.read_browser_task(recover=True)
    task = _wait(h)
    assert task['status'] in {'failed', 'timeout'}, task
    assert task['submission_unknown'] is True and _UNKNOWN in task['error']
    assert len(h.posts) == 1


# ---- Nano Banana 3 through soon's Runware channel (#680) shares the same download route ----------------


@pytest.fixture
def nb3(nb3_680, monkeypatch):
    h = nb3_680
    h.output = _r682_noise_png()
    monkeypatch.setattr(download_route, 'DIRECT_STALL_SECONDS', 0.5)
    monkeypatch.setattr(download_route, 'DIRECT_STALL_BYTES', 64 * 1024)
    h.proxy_asked = []
    monkeypatch.setattr(download_route, 'proxy_for', lambda url: h.proxy_asked.append(url))
    _r682_asset(h, 'slow')
    return h


def test_682_nb3_browser_download_stall_is_retrievable_through_the_proxy_route(nb3):
    h = nb3
    assert _nb3_submit(h).status_code == 202
    started = time.monotonic()
    task = _wait(h)

    assert time.monotonic() - started < 10
    assert h.proxy_asked and all(_ASSET_PATH in url for url in h.proxy_asked), h.proxy_asked
    assert task['status'] == 'download_failed', task
    assert not task.get('submission_unknown')
    assert '可重新取回' in task['error'] and '不扣费' in task['error'] and _UNKNOWN not in task['error']
    slot = _pending_receipt(h)['slots']['0']
    assert slot['soon_runware'] is True and slot['completed'] is True

    _r682_asset(h, 'fast')
    response = h.client.post(
        f"/api/project-library/{h.pid}/image-result-downloads/{task['download']['history_id']}/redownload")
    assert response.status_code == 200, response.text
    h.assert_archived(_wait(h))
    assert len(h.posts) == 1 and all(method == 'GET' for method, _ in h.calls[1:])


def test_682_nb3_agent_download_uses_the_proxy_route_and_fails_fast(nb3):
    h = nb3
    _set_agent_nb3(h)
    started = time.monotonic()
    h.run('agent')

    assert time.monotonic() - started < 15
    assert h.proxy_asked and all(_ASSET_PATH in url for url in h.proxy_asked), h.proxy_asked
    assert len(h.posts) == 1
