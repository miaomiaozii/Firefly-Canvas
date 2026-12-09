"""#585 return: classify Soon H3 failures at the Fal POST boundary, offline."""
import asyncio
import copy
import errno
import json
import socket

import httpcore
from httpcore._backends.anyio import AnyIOBackend
import httpx
import pytest

import main
from app.routers import api_project_library
from app.services import generation, image_transport
from tests.test_soon_async_edits_590 import soon_edits_590  # noqa: F401
from tests.test_soon_h3_fal_585 import (  # noqa: F401
    _KEY, _ORIGIN, _QUEUE, _set_agent_h3, _submit_browser, h3_fal_585,
)


_CREATE_CLIENT_585_BOUNDARY = image_transport.create_image_transport_client
_CONNECT_585_BOUNDARY = socket.socket.connect
_CONNECT_EX_585_BOUNDARY = socket.socket.connect_ex
_DNS_585_BOUNDARY = '[Errno 11001] getaddrinfo failed'
_UNSENT_585_BOUNDARY = '无法连接服务商（网络或 DNS 问题），请求没有发出，未扣费，可以直接重新生成。'


@pytest.fixture
def h3_submit_boundary_585(h3_fal_585, monkeypatch):
    h = h3_fal_585
    checkpoints = []
    attach = h.store.attach_media_generation_provider_task

    def observe_checkpoint(project_id, task_id, receipt):
        checkpoints.append((task_id, copy.deepcopy(receipt)))
        return attach(project_id, task_id, receipt)

    def forbid_resolution(host, port, *_args, **_kwargs):
        pytest.fail(f'unexpected DNS lookup {host}:{port}')

    monkeypatch.setattr(h.store, 'attach_media_generation_provider_task', observe_checkpoint)
    monkeypatch.setattr(socket, 'getaddrinfo', forbid_resolution)
    try:
        yield h, checkpoints
    finally:
        with main.CANVAS_TASK_LOCK:
            for task_id, task in list(main.CANVAS_TASKS.items()):
                if task.get('project_id') == h.pid:
                    main.CANVAS_TASKS.pop(task_id)
            main.PROJECT_IMAGE_GENERATION_ORPHANS.pop(h.pid, None)


def _install_h3_submit_wire_585(monkeypatch, route, failure, *, loopback=None, legacy=False):
    post = ('POST', httpx.URL(f'{_QUEUE}/{route}'))
    attempted, received, traces, socket_attempts, resolutions = [], [], [], [], []

    if failure == 'refused':
        assert loopback is not None
        native_connect_tcp = AnyIOBackend.connect_tcp

        async def map_soon_tcp(backend, host, port, *args, **kwargs):
            # Only the TCP destination changes. HTTPX/transport trace still sees the real Soon URL.
            assert (host, port) == (post[1].host, 443)
            loop = asyncio.get_running_loop()
            native_sock_connect = loop.sock_connect

            async def observe_sock_connect(sock, address):
                assert address == loopback
                try:
                    await native_sock_connect(sock, address)
                except OSError as exc:
                    socket_attempts.append((address, type(exc), exc.errno, getattr(exc, 'winerror', None)))
                    raise
                else:
                    socket_attempts.append((address, None, None, None))

            # Windows Proactor uses ConnectEx directly; sock_connect sees both Proactor and selector attempts.
            with monkeypatch.context() as local:
                local.setattr(loop, 'sock_connect', observe_sock_connect)
                return await native_connect_tcp(backend, *loopback, *args, **kwargs)

        def guarded_connect(sock, address):
            assert address == loopback, f'unexpected TCP destination: {address!r}'
            return _CONNECT_585_BOUNDARY(sock, address)

        def guarded_connect_ex(sock, address):
            assert address == loopback, f'unexpected TCP destination: {address!r}'
            return _CONNECT_EX_585_BOUNDARY(sock, address)

        monkeypatch.setattr(AnyIOBackend, 'connect_tcp', map_soon_tcp)
        monkeypatch.setattr(socket.socket, 'connect', guarded_connect)
        monkeypatch.setattr(socket.socket, 'connect_ex', guarded_connect_ex)
    elif failure == 'dns' and not legacy:
        def fail_soon_dns(host, port, *_args, **_kwargs):
            if isinstance(host, bytes):
                host = host.decode('ascii')
            assert (host, port) == (post[1].host, 443)
            resolutions.append((host, port))
            raise socket.gaierror(11001, 'getaddrinfo failed')

        monkeypatch.setattr(socket, 'getaddrinfo', fail_soon_dns)

    async def trace(name, info):
        traces.append((name, info))

    async def record_post(request):
        attempted.append((request.method, request.url))
        assert attempted[-1] == post
        assert request.headers['authorization'] == f'Bearer {_KEY}'
        request.extensions['trace'] = trace

    def peer_receive(request):
        if legacy:
            raise httpx.ConnectError(_DNS_585_BOUNDARY, request=request)
        body = json.loads(request.content)
        assert bool(body.get('image_urls')) is (route == 'edit')
        received.append((request.method, request.url))
        if failure == 'read-timeout':
            raise httpx.ReadTimeout('request consumed, no ACK', request=request)
        assert failure == 'may-have-started'
        exc = httpx.ConnectError('connect-shaped error after possible upload', request=request)
        exc._image_submit_may_have_started = True
        raise exc

    def offline_client(provider=None, **options):
        assert options['target_url'] == _ORIGIN and options['direct'] is False
        assert options['max_upload_retries'] == 0, 'H3 Fal must not enable transport POST retries'
        http_options = {'trust_env': False, 'event_hooks': {'request': [record_post]}}
        if legacy or failure in {'read-timeout', 'may-have-started'}:
            http_options['transport'] = httpx.MockTransport(peer_receive)
        if legacy:
            # An adapter owns no SDK retry budget; leave its raw ConnectError unfinalized.
            return httpx.AsyncClient(timeout=options['timeout'], **http_options)
        return _CREATE_CLIENT_585_BOUNDARY(provider, **options, **http_options)

    monkeypatch.setattr(generation, '_create_image_transport_client', offline_client)
    return post, attempted, received, traces, socket_attempts, resolutions


def _assert_h3_submit_connect_trace_585(post, traces, *, refused):
    (started, target), (failed, outcome) = traces
    assert (started, failed) == ('connection.connect_tcp.started', 'connection.connect_tcp.failed')
    assert (target['host'], target['port']) == (post[1].host, 443)
    assert isinstance(outcome['exception'], httpcore.ConnectError)
    if not refused:
        assert 'getaddrinfo failed' in str(outcome['exception'])


def _read_h3_submit_journal_585(h, checkpoints, *rows):
    with h.reopen() as reader:
        canvas = reader.canvas(h.pid)
    assert not any(node.get('pendingTasks') for node in canvas['nodes'])
    history, = [entry for entry in canvas['history'] if entry.get('task_id') == h.task_id]
    assert history['outputs'] == []
    project = h.store.root / h.pid
    for checkpoint in (project / 'private-image-polls').glob('*.json'):
        private = json.loads(checkpoint.read_text(encoding='utf-8'))
        assert not any(slot.get('task_id') for slot in private['slots'].values())
    for row in (*rows, history):
        assert row['status'] == 'failed' and not row.get('upstream_task_id')
        assert not row.get('can_recover') and not row.get('bound_image_poll')
        assert not any(slot.get('task_id') for slot in (row.get('image_poll') or {}).get('slots', {}).values())
    for _, receipt in checkpoints:
        # A pre-POST dispatch marker is not a provider receipt; even transient accepted slots are forbidden.
        assert not any(slot.get('task_id') for slot in receipt['slots'].values())
    return history


@pytest.mark.parametrize('route', ['text-to-image', 'edit'])
@pytest.mark.parametrize('failure', ['dns', 'refused', 'read-timeout', 'may-have-started'])
def test_585_return_browser_h3_submit_boundary(h3_submit_boundary_585, monkeypatch, route, failure):
    h, checkpoints = h3_submit_boundary_585
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as reserved:
        loopback = None
        if failure == 'refused':
            if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
                reserved.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            reserved.bind(('127.0.0.1', 0))
            loopback = reserved.getsockname()
            assert loopback[1] != 3000 and reserved.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN) == 0
        post, attempted, received, traces, socket_attempts, resolutions = _install_h3_submit_wire_585(
            monkeypatch, route, failure, loopback=loopback,
        )
        response = _submit_browser(h, refs=[h.reference['asset_id']] if route == 'edit' else [])
        assert response.status_code == 202, response.text
        task = h.wait_browser()
        h.forget_browser_worker()
        recovered = h.read_browser_task(recover=True)

    unsent = failure in {'dns', 'refused'}
    assert attempted == [post] and received == ([] if unsent else [post])
    assert resolutions == ([(post[1].host, 443)] if failure == 'dns' else [])
    if loopback:
        (address, error, code, windows_code), = socket_attempts
        assert address == loopback and error is not None and issubclass(error, OSError)
        # Windows IOCP can report ERROR_CONNECTION_REFUSED (1225) instead of WSAECONNREFUSED.
        assert code == errno.ECONNREFUSED or windows_code in {1225, 10061}
    else:
        assert not socket_attempts
    if unsent:
        _assert_h3_submit_connect_trace_585(post, traces, refused=failure == 'refused')
    history = _read_h3_submit_journal_585(h, checkpoints, task, recovered)
    live_history = task['result']['history_record']
    reopened_history = recovered['result']['history_record']
    print(f'{route}/{failure}: POSTs={len(attempted)} peer consumed={len(received)} TCP={socket_attempts}; '
          f'unknown={history.get("submission_unknown")} failure={history.get("failure")} error={history["error"]}')
    for row in (task, recovered, history, live_history, reopened_history):
        assert row['submission_unknown'] is (not unsent)
        assert row['error'] == history['error']
    if unsent:
        assert all(row['failure']['code'] == 'IMAGE_SUBMIT_NOT_SENT'
                   for row in (history, live_history, reopened_history))
        assert history['error'] == _UNSENT_585_BOUNDARY
        assert not history.get('image_poll')
    else:
        assert '可能已扣费' in history['error']
        assert all(row.get('failure', {}).get('code') != 'IMAGE_SUBMIT_NOT_SENT'
                   for row in (history, live_history, reopened_history))


@pytest.mark.parametrize('legacy', [False, True], ids=['sdk-final', 'legacy-adapter'])
def test_585_return_agent_h3_unsent_respects_retry_owner(h3_submit_boundary_585, monkeypatch, legacy):
    h, checkpoints = h3_submit_boundary_585
    _set_agent_h3(h)
    post, attempted, received, traces, socket_attempts, resolutions = _install_h3_submit_wire_585(
        monkeypatch, 'edit', 'dns', legacy=legacy,
    )
    task = h.run('agent')
    row, = h.batch['items']
    history = _read_h3_submit_journal_585(h, checkpoints, task, row)
    print(f'agent/legacy={legacy}: POSTs={len(attempted)} peer consumed={len(received)} '
          f'attempts={row["attempts"]} failure={row["failure"]}')
    expected_attempts = 2 if legacy else 1
    assert row['attempts'] == expected_attempts
    assert attempted == [post] * expected_attempts and not received and not socket_attempts
    assert resolutions == ([] if legacy else [(post[1].host, 443)])
    if not legacy:
        _assert_h3_submit_connect_trace_585(post, traces, refused=False)
    for failure in (row['failure'], task['failure'], history['failure']):
        assert failure['code'] == 'TRANSIENT' and failure['message'] == _UNSENT_585_BOUNDARY
    assert history['submission_unknown'] is False and history['image_submit_not_sent'] is True
    assert history['automatic_retry'] is legacy and history['replay_safe'] is legacy


@pytest.mark.parametrize(('statuses', 'confirmed'), [
    ((200, 204), True), ((200, 503), False), ((302, 204), False), ((None, 204), False), ((), False),
], ids=['all-confirmed', 'one-refused', 'redirect', 'unbound', 'no-unresolved'])
def test_684_h3_cancel_requires_every_unresolved_bound_slot(monkeypatch, statuses, confirmed):
    settled_index = str(len(statuses))
    slots = {str(i): {'soon_h3': True, 'task_id': f'upstream-{i}'} for i in range(len(statuses))}
    slots[settled_index] = {'soon_h3': True, 'task_id': 'already-settled', 'settled': True}
    receipt = {'history_id': 'history', 'slots': slots}
    attempts, retired = [], []

    async def bound_profile(project_id, provider_id, history_id, index, slot):
        assert (project_id, provider_id, history_id) == ('project', 'h3', 'history')
        assert slot is slots[index]
        status = statuses[int(index)]
        return {}, {}, {'cancel': f'http://127.0.0.1/{index}'} if status is not None else None

    def offline_transport(*_args, **_kwargs):
        def handle(request):
            index = int(request.url.path[1:])
            assert request.method == 'PUT'
            attempts.append(index)
            return httpx.Response(statuses[index], headers={'Location': '/unexpected'} if statuses[index] == 302 else {})
        return httpx.AsyncClient(transport=httpx.MockTransport(handle))

    async def retire(project_id, owned_receipt, indexes):
        assert project_id == 'project' and owned_receipt is receipt
        retired.extend(indexes)

    monkeypatch.setattr(api_project_library, '_bound_image_poll_profile', bound_profile)
    monkeypatch.setattr(generation, '_create_image_transport_client', offline_transport)
    monkeypatch.setattr(api_project_library, '_retire_private_image_polls', retire)

    result = asyncio.run(api_project_library.cancel_bound_h3_image_requests('project', 'h3', receipt))

    assert attempts == [i for i, status in enumerate(statuses) if status is not None]
    assert retired == list(slots)
    assert result is confirmed
