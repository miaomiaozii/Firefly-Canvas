"""#730: paid image generation under injected soon faults, over real loopback TCP.

Every cell asserts the five invariants of audit §5.6(b). A cell main does not satisfy yet is a strict
xfail that names the owning ticket, and it only xfails on exactly those invariants: any other violation,
or a listed gap that silently closes, fails the run.
"""
import asyncio
import base64
import hashlib
import io
import json
import logging
import os
import re
import socket
import threading
import time
import uuid
from pathlib import Path

import httpcore
import pytest
from httpcore._backends.anyio import AnyIOBackend
from PIL import Image

import main
from app.core import normalize_image_model_capabilities
from app.services import agents, generation, image_transport, result_downloads
from tests.fault_injection.fake_soon import API_HOST, RESULT_HOST, RESULT_IP, FakeSoon
from tests.test_soon_async_edits_590 import _MODEL, _PROMPT, _PROVIDER, soon_edits_590  # noqa: F401


TASK_TIMEOUT = 1.0
# The grace absorbs host contention: with two full suites on the machine, the write-up after the deadline
# fires (history and canvas commits) once kept a timed-out task "running" 1 s past the deadline and busy
# 2.5 s past it. The waits ② guards against are far longer (fixture poll timeout 5 s, production read
# 1800 s / poll 1500 s), so this grace still separates them.
GRACE = 2.0
# Cells whose outcome the deadline does not decide run with this limit (#751): under host load a refused-then-
# retried success outgrew 1 s and the deadline turned it into a timeout. Arming never precedes the submit, so
# this deadline can only fire in a run that ② already reports as late.
SELF_ENDING_TIMEOUT = TASK_TIMEOUT + GRACE
# Between wake-ups the harness re-checks only this often (#751): status reads and project opens at 100 Hz ran
# inside the very deadline windows the cells measure and starved the generation thread under load. The browser
# polls every 2 s.
_RECHECK = 0.25
_NATIVE = 'gemini-nano-banana-3'
_RUNWARE = 'runware/google-gemini-nano-banana-3'
_TERMINAL = {'succeeded', 'failed', 'timeout', 'cancelled', 'download_failed', 'partial_failed'}
# Wording that invites the user to pay again; forbidden once the ledger shows an undelivered charge.
_SAFE_WORDING = ('安全失败', '未扣费', '可以直接重新生成', '可重试', '可以重试', '可按相同参数重试', '稍后重试', '请重试')
_TAG = re.compile(r'\[gen-task ([^\]\s]+)\]')
_REAL_CLIENT = image_transport.create_image_transport_client
_REAL_CONNECT_TCP = AnyIOBackend.connect_tcp
_REAL_CONNECT = socket.socket.connect
_REAL_CONNECT_EX = socket.socket.connect_ex


CHANNELS = ('C1', 'C2', 'C3', 'C4')
# 'deadline' names the channels where the task deadline decides the outcome, so the cell runs with TASK_TIMEOUT:
# a provider that never answers, or any failed POST on C1, whose native retrieval runs until a reserve before the
# deadline. That reserve ends such a run before SELF_ENDING_TIMEOUT, so ② would not catch a missing tag: with a
# 3 s limit d03-C1 ended at 2.4 s instead of 0.9 s, still `failed`.
FAULTS = {
    'd01-refused': {'refuse': 1},
    'd02-rst-upload': {'posts': ['rst_upload'], 'big_reference': True, 'deadline': ('C1',)},
    'd03-503-unbilled': {'posts': ['503_unbilled'], 'deadline': ('C1',)},
    'd04-503-billed': {'posts': ['503_billed'], 'deadline': ('C1',)},
    'd05-524-billed': {'posts': ['524_billed'], 'deadline': ('C1',)},
    'd05-524-refunded': {'posts': ['524_refunded'], 'deadline': ('C1',)},
    'd06-502': {'posts': ['502'], 'deadline': ('C1',)},
    'd07-hang': {'posts': ['hang'], 'deadline': CHANNELS},
    'd08-trickle-cut': {'posts': ['trickle_cut'], 'deadline': ('C1',)},
    'd09-poll-5xx': {'polls': [502, 503, 'pending', 504, 'success'], 'async_only': True},
    'd10-poll-forever': {'polls': ['forever'], 'async_only': True, 'deadline': CHANNELS},
    'd11-download-stuck': {'downloads': ['hang'], 'async_only': True, 'deadline': CHANNELS},
    'd11-download-409': {'downloads': [409], 'async_only': True},
    'd11-download-410': {'downloads': [410], 'async_only': True},
    'd12-archive-fail': {'archive_fail': True},
    'd13-1-of-4-timeout': {'posts': ['ok', 'ok', 'hang', 'ok'], 'n': 4, 'deadline': CHANNELS},
    'd14-same-node-interleave': {'posts': ['ok', 'hang', 'ok'], 'n': 2, 'interleave': True, 'deadline': CHANNELS},
}
_CHANNEL_PATHS = {'C1': ':generateContent', 'C2': '/runware/v1', 'C3': '/v1/images/edits', 'C4': '/v1/images/generations'}
# Sampled Agent entries (audit §5.6(b)): A1 = Agent tool batch, A2 = default online adapter.
AGENT_CELLS = [('d03-503-unbilled', 'C3', 'A1'), ('d04-503-billed', 'C3', 'A1'), ('d07-hang', 'C3', 'A1'),
               ('d04-503-billed', 'C3', 'A2'), ('d07-hang', 'C1', 'A2')]

# Invariant gaps main still has, keyed by cell id → {invariant: owning tickets}. Drop an entry when its ticket
# lands; the strict xfail turns the first green run into a failure so the table cannot go stale.
# ⑤ everywhere: product logs tag every task as "[gen-task project_]" (task_id[:8]) and no line names the task.
GLOBAL_KNOWN = {'⑤': '#734'}
KNOWN = {
    # Edits / generations write the receipt only after the POST returns, so a charged job behind a lost
    # response has no id to retrieve (#729); generations then also offers "可按相同参数重试" after a 503, 502 or cut
    # (a 524 no longer does, #720).
    'd04-503-billed-C3': {'①': '#729'},
    'd04-503-billed-C4': {'①': '#729', '④': '#729'},
    'd05-524-billed-C3': {'①': '#729'},
    'd05-524-billed-C4': {'①': '#729'},
    'd06-502-C3': {'①': '#729'},
    'd06-502-C4': {'①': '#729', '④': '#729'},
    'd07-hang-C3': {'①': '#729'},
    'd07-hang-C4': {'①': '#729'},
    'd08-trickle-cut-C3': {'①': '#729'},
    'd08-trickle-cut-C4': {'①': '#729', '④': '#729'},
    'd13-1-of-4-timeout-C3': {'①': '#729'},
    'd13-1-of-4-timeout-C4': {'①': '#729'},
    'd14-same-node-interleave-C3': {'①': '#729'},
    'd14-same-node-interleave-C4': {'①': '#729'},
    'd04-503-billed-C3-A1': {'①': '#729', '④': '#729'},
    'd07-hang-C3-A1': {'①': '#729'},
    # The default Agent adapter keeps no receipt and reports its own timeout as "任务已安全失败" (#731).
    'd04-503-billed-C3-A2': {'①': '#731'},
    'd07-hang-C1-A2': {'①': '#731', '④': '#731'},
}


class KnownGap(Exception):
    """Raised only when a cell violates exactly the invariants its tickets own."""


def _cells():
    cells = [(fault, channel, 'browser') for fault, spec in FAULTS.items() for channel in CHANNELS
             if not (spec.get('async_only') and channel == 'C1')] + AGENT_CELLS
    params = []
    for fault, channel, entry in cells:
        cell_id = f'{fault}-{channel}' + ('' if entry == 'browser' else f'-{entry}')
        known = {**GLOBAL_KNOWN, **KNOWN.get(cell_id, {})}
        marks = ()
        if known:
            tickets = ' '.join(sorted({ticket for value in known.values() for ticket in value.split()}))
            marks = pytest.mark.xfail(strict=True, raises=KnownGap, reason=f'{tickets}: invariants {"".join(sorted(known))}')
        params.append(pytest.param(fault, channel, entry, known, id=cell_id, marks=marks))
    return params


@pytest.fixture(scope='module', autouse=True)
def _shared_tls_context_built():
    # The CA bundle is parsed once per process (#699), inside whichever cell runs first: under load that put
    # 0.5 s or more into the deadline window of d01-refused-C1, the first cell of the file (#751).
    asyncio.run(image_transport.shared_tls_context())
    asyncio.run(image_transport.shared_tls_context(trust_env=False))


@pytest.fixture(scope='module')
def fake_soon():
    server = FakeSoon().start()
    try:
        yield server
    finally:
        server.stop()


@pytest.fixture
def matrix_730(soon_edits_590, fake_soon, monkeypatch, caplog):
    h, server = soon_edits_590, fake_soon
    server.reset()
    loopback = ('127.0.0.1', server.port)

    def transport(provider=None, **options):
        # Real httpcore stack: only the TCP destination below is redirected, not the HTTP client.
        options['trust_env'] = False
        return _REAL_CLIENT(provider, **options)

    async def connect_tcp(backend, host, port, *args, **kwargs):
        assert (host, port) in {(API_HOST, 443), (RESULT_IP, 443)}, f'unexpected TCP destination {host}:{port}'
        if host == API_HOST and server.take_refusal(host):
            raise httpcore.ConnectError('[WinError 10061] target machine actively refused it') from ConnectionRefusedError(
                10061, 'connection refused')
        stream = await _REAL_CONNECT_TCP(backend, *loopback, *args, **kwargs)

        async def plaintext(*_args, **_kwargs):
            return stream

        # The URLs stay https://api.soonstudio.ai because soon routing keys on that exact origin; the fake speaks
        # plain HTTP, so the TLS upgrade is the one step skipped.
        stream.start_tls = plaintext
        return stream

    def guarded_connect(sock, address):
        assert address == loopback, f'unexpected TCP destination {address!r}'
        return _REAL_CONNECT(sock, address)

    def guarded_connect_ex(sock, address):
        assert address == loopback, f'unexpected TCP destination {address!r}'
        return _REAL_CONNECT_EX(sock, address)

    def resolve(host, port, *_args, **_kwargs):
        assert host == RESULT_HOST, f'unexpected DNS lookup {host}:{port}'
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', (RESULT_IP, port))]

    monkeypatch.setattr(generation, '_create_image_transport_client', transport)
    monkeypatch.setattr(image_transport, 'create_image_transport_client', transport)
    monkeypatch.setattr(AnyIOBackend, 'connect_tcp', connect_tcp)
    monkeypatch.setattr(socket.socket, 'connect', guarded_connect)
    monkeypatch.setattr(socket.socket, 'connect_ex', guarded_connect_ex)
    monkeypatch.setattr(socket, 'getaddrinfo', resolve)
    monkeypatch.setenv('FIREFLY_IMAGE_GENERATION_TASK_TIMEOUT_SECONDS', str(TASK_TIMEOUT))
    monkeypatch.setattr(main, 'PROJECT_AGENT_TASK_TIMEOUT_SECONDS', TASK_TIMEOUT)
    monkeypatch.setattr(image_transport, '_RETRY_DELAYS', (0.05, 0.05))
    monkeypatch.setattr(generation, 'RESPONSES_POLL_INTERVAL', 0.02)
    monkeypatch.setattr(result_downloads, 'BACKOFF', (0, 0, 0))
    monkeypatch.setattr(result_downloads, 'STALL_SECONDS', 0.3)
    monkeypatch.setattr(result_downloads, '_READ_TIMEOUT', 0.5)
    monkeypatch.setattr(result_downloads, '_SEGMENT_RETRY_DELAY', 0)
    h.wake, h.commits = threading.Condition(), 0
    real_broadcast = type(main.manager).broadcast_canvas_updated

    async def broadcast_canvas_updated(self, *args, **kwargs):
        # Every canvas commit a task publishes is announced here, so the harness can sleep until one happens.
        try:
            return await real_broadcast(self, *args, **kwargs)
        finally:
            _wake(h)

    monkeypatch.setattr(type(main.manager), 'broadcast_canvas_updated', broadcast_canvas_updated)
    caplog.set_level(logging.INFO)
    h.server, h.caplog, h.legacy_caps = server, caplog, dict(h.provider['image_model_capabilities'])
    try:
        yield h
    finally:
        server.reset()
        _drain(h, timeout=2)
        with main.CANVAS_TASK_LOCK:
            for task_id, task in list(main.CANVAS_TASKS.items()):
                if task.get('project_id') == h.pid:
                    main.CANVAS_TASKS.pop(task_id)
            main.PROJECT_IMAGE_GENERATION_ORPHANS.pop(h.pid, None)


# -- channel / fault setup ------------------------------------------------------------------------------

def _use_channel(h, channel):
    reference = [h.reference['asset_id']]
    if channel == 'C1':
        # Standard-resolution NB3 with references goes to the multipart edit endpoint (#591), so native cells
        # send none; only the 8K route keeps references on generateContent.
        h.provider.update(image_models=[_NATIVE], image_model_capabilities={})
        h.model, h.extra, h.refs = _NATIVE, {'aspect_ratio': '1:1', 'resolution': '1k'}, []
    elif channel == 'C2':
        h.provider.update(base_url=f'https://{API_HOST}', image_models=[_RUNWARE, _MODEL])
        h.provider['image_model_capabilities'] = normalize_image_model_capabilities(
            h.legacy_caps, h.provider['image_models'], h.provider)
        h.model, h.extra, h.refs = _RUNWARE, {'aspect_ratio': '1:1', 'resolution': '1k', 'output_format': ''}, reference
    else:
        # C3 = multipart edits (has references), C4 = openai-json generations (none).
        h.model, h.extra, h.refs = _MODEL, {'quality': 'high'}, reference if channel == 'C3' else []


def _big_reference(h):
    noise = Image.frombytes('RGB', (512, 512), os.urandom(512 * 512 * 3))
    buffer = io.BytesIO()
    noise.save(buffer, 'PNG')
    return h.store.import_media(h.pid, buffer.getvalue(), 'reference-730-large.png', 'image/png')['asset_id']


def _fail_generated_archives(h):
    def failing(real):
        def call(*args, **kwargs):
            source = next((value for value in args if isinstance(value, dict)), kwargs.get('source_info'))
            if isinstance(source, dict) and source.get('type') == 'online_generation':
                raise OSError(28, 'No space left on device (#730 injected)')
            return real(*args, **kwargs)
        return call

    for name in ('import_media', 'import_media_file'):
        h.monkeypatch.setattr(h.store, name, failing(getattr(h.store, name)))


# -- running one entry ----------------------------------------------------------------------------------

def _wake(h):
    with h.wake:
        h.commits += 1
        h.wake.notify_all()


def _worker_ended(h, task_id):
    """An event set when the task's worker returns; already set when it is gone."""
    ended = threading.Event()
    with main.CANVAS_TASK_LOCK:
        worker = main.PROJECT_IMAGE_GENERATION_FUTURES.get(task_id)
    if worker is None:
        ended.set()
    else:
        worker.add_done_callback(lambda _future: (ended.set(), _wake(h)))
    return ended


class TaskRun:
    def __init__(self, task_id, n, started):
        self.task_id, self.n, self.started = task_id, n, started
        self.status, self.payload, self.elapsed, self.history, self.jobs = None, {}, None, {}, []


def _matrix_submit(h, n):
    body = {'prompt': _PROMPT, 'routing_mode': 'manual', 'provider_id': _PROVIDER, 'model': h.model, 'size': '1024x1024',
            'reference_asset_ids': h.refs, 'result_node_id': 'result', 'base_revision': h.store.canvas(h.pid)['revision'],
            'n': n, **h.extra}
    started = time.monotonic()
    for _ in range(5):
        response = h.client.post(f'/api/project-library/{h.pid}/image-generation-tasks', json=body)
        # A task already in flight keeps committing to the canvas; like the browser, rebase and resubmit.
        if response.status_code != 409 or 'canvas' not in (response.json().get('detail') or {}):
            break
        body['base_revision'] = response.json()['detail']['canvas']['revision']
    assert response.status_code == 202, response.text
    return TaskRun(response.json()['task_id'], n, started)


def _matrix_wait(h, *runs):
    """Watch the runs together: each elapsed is when that run's own terminal status was first seen."""
    # Waiting for them one after another dated an interleaved task's end to the end of its sibling (#751).
    ended = {run.task_id: _worker_ended(h, run.task_id) for run in runs}
    looks = {run.task_id: 0.0 for run in runs}
    watching, seen = list(runs), None
    while watching:
        with h.wake:
            commits = h.commits
        # A task publishes its terminal status with a canvas commit, so every commit is a moment to look.
        committed, seen = commits != seen, commits
        for run in list(watching):
            now = time.monotonic()
            if not committed and now < looks[run.task_id]:
                continue
            response = h.client.get(f'/api/project-library/{h.pid}/image-generation-tasks/{run.task_id}?recover=0')
            assert response.status_code == 200, response.text
            run.payload = response.json()
            run.status = run.payload.get('status')
            now = time.monotonic()
            # Observe one second past the grace so a ② failure reports how late the task ended, not just "running".
            if run.status in _TERMINAL or now > run.started + TASK_TIMEOUT + GRACE + 1.0:
                run.elapsed = now - run.started if run.status in _TERMINAL else None
                watching.remove(run)
            # The worker publishes the terminal status before it returns, so its return is the moment to look.
            looks[run.task_id] = now + (0.01 if ended[run.task_id].is_set() else _RECHECK)
        if watching:
            pause = min(looks[run.task_id] for run in watching) - time.monotonic()
            with h.wake:
                if h.commits == commits and pause > 0:
                    h.wake.wait(pause)
    return list(runs)


def _drain(h, timeout=1.5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with main.CANVAS_TASK_LOCK:
            busy = [task_id for task_id, task in main.CANVAS_TASKS.items()
                    if task.get('project_id') == h.pid and task_id in main.PROJECT_IMAGE_GENERATION_FUTURES]
        if not busy:
            return
        time.sleep(0.01)


def _await_interleaving_point(h, first):
    """Task A has both POSTs in flight and one archived sibling on the node before task B starts."""
    # A's own deadline bounds this wait: the point comes while A runs or not at all. A wall clock started at
    # the submit ran out under load before the product had even armed A's deadline (#751).
    ended = _worker_ended(h, first.task_id)
    give_up = first.started + TASK_TIMEOUT + GRACE + 1.0
    looked, look_again, images = None, 0.0, []
    while True:
        with h.wake:
            commits = h.commits
        now = time.monotonic()
        # The node only changes with a canvas commit, so the project is opened once per commit; the slow
        # re-look covers a commit that is not announced.
        if commits != looked or now >= look_again:
            looked, look_again, images = commits, now + _RECHECK, _node_images(h)
        # Seen only after A ended, B could no longer interleave with it.
        assert not ended.is_set() and now < give_up, 'cell setup did not reach its interleaving point'
        if images and len(h.server.snapshot()['attempts']) >= 2:
            return
        with h.wake:
            if h.commits == commits:
                # With the sibling on the node only the hung POST can still be missing. The fake does not
                # announce POSTs, and counting them is a lock and a list copy.
                h.wake.wait(0.02 if images else max(0.0, look_again - time.monotonic()))


def _node_images(h):
    node = h.store.find_canvas_node(h.pid, 'result')
    return list(node.get('images') or [])


def _run_browser(h, spec):
    n = spec.get('n', 1)
    if not spec.get('interleave'):
        return _matrix_wait(h, _matrix_submit(h, n))
    first = _matrix_submit(h, n)
    _await_interleaving_point(h, first)
    # B is one answered POST, so the deadline does not decide its outcome. A read its own limit before its
    # POSTs went out and keeps the 1 s that kills its hung sibling.
    h.monkeypatch.setenv('FIREFLY_IMAGE_GENERATION_TASK_TIMEOUT_SECONDS', str(SELF_ENDING_TIMEOUT))
    return _matrix_wait(h, first, _matrix_submit(h, 1))


def _run_agent_batch(h):
    started = time.monotonic()
    payload = h.run('agent')
    run = TaskRun(h.task_id, 1, started)
    run.payload, run.status, run.elapsed = payload, payload.get('status'), time.monotonic() - started
    return [run]


def _matrix_run_adapter(h):
    run = TaskRun(f'agent_img_{uuid.uuid4().hex}', 1, time.monotonic())
    request = {'project_id': h.pid, 'task_id': run.task_id, 'prompt': _PROMPT, 'count': 1,
               'params': {'provider_id': _PROVIDER, 'model': h.model, 'size': '1024x1024',
                          'reference_asset_ids': h.refs, **h.extra}}
    try:
        result = asyncio.run(agents._agent_call_adapter(request, 'image'))
    except Exception as exc:  # the adapter's failure text is part of what is under test
        run.status, run.payload, run.returned = 'failed', {'error': str(exc)}, []
    else:
        run.status, run.payload = 'succeeded', {'images': len(result['images'])}
        run.returned = [base64.b64decode(item['value']) for item in result['images'] if item.get('type') == 'b64']
    run.elapsed = time.monotonic() - run.started
    return [run]


# -- the five invariants --------------------------------------------------------------------------------

def _durable_bytes(root):
    # Receipts live in the live JSON documents (history image_poll slots, canvas pendingTasks,
    # private-image-polls / private-result-downloads); *.json.bak snapshots and ops.db are not
    # something the product retrieves from, so an id found only there does not count.
    chunks = []
    for path in Path(root).rglob('*.json'):
        try:
            chunks.append(path.read_bytes())
        except FileNotFoundError:  # an atomic-write temp renamed away between listing and reading
            continue
    return b'\n'.join(chunks)


def _evaluate(h, runs, channel, *, interleave=False):
    snapshot = h.server.snapshot()
    attempts = snapshot['attempts']
    # Harness guard: a cell that silently routed elsewhere would test the wrong channel.
    assert not snapshot['unrouted'], f'requests the fake does not serve: {snapshot["unrouted"]}'
    paths = {attempt.path for attempt in attempts if attempt.kind == 'post'}
    assert all(path.endswith(_CHANNEL_PATHS[channel]) for path in paths), f'{channel} cell posted to {paths}'
    with h.reopen() as reader:
        canvas = reader.canvas(h.pid)
        # A2 never touches the canvas, so the result node may not have been persisted yet.
        node = next((node for node in canvas['nodes'] if node['id'] == 'result'), {})
        delivered = {hashlib.sha256(Path(reader.media_record(h.pid, image['asset_id'])['path']).read_bytes()).hexdigest()
                     for image in node.get('images') or [] if image.get('asset_id')}
        for run in runs:
            records = [record for record in canvas['history'] if record.get('task_id') == run.task_id]
            run.history = records[-1] if records else {}
    if interleave and channel == 'C1':
        # The held native job can still be missing (#720); it must not excuse losing either delivered sibling.
        answered = [snapshot['jobs'][attempt.job] for attempt in attempts if attempt.kind == 'post' and attempt.behavior == 'ok']
        assert len(answered) == 2 and all(job.sha256 in delivered for job in answered), (
            'interleaved siblings already returned by the provider must remain on the node (#727)'
        )
    for run in runs:
        delivered |= {hashlib.sha256(data).hexdigest() for data in getattr(run, 'returned', ())}
    durable = _durable_bytes(h.store.root)
    # Attempts arrive in task order: every task submits before the next one starts.
    posted = [attempt for attempt in attempts if attempt.job]
    offset = 0
    for index, run in enumerate(runs):
        take = len(posted) - offset if index == len(runs) - 1 else run.n
        run.jobs = [snapshot['jobs'][attempt.job] for attempt in posted[offset:offset + take]]
        offset += take
    settled = [job for job in snapshot['jobs'].values() if job.state == 'settled']
    violations = {}

    lost = [job.id for job in settled
            if job.sha256 not in delivered and not any(ident.encode() in durable for ident in job.ids)]
    if lost:
        violations['①'] = f'settled but neither on the node nor in a durable receipt: {lost}'

    slow = [f'{run.task_id}: {run.status} after {run.elapsed if run.elapsed is None else round(run.elapsed, 2)}s'
            for run in runs if run.elapsed is None or run.elapsed > TASK_TIMEOUT + GRACE]
    if slow:
        violations['②'] = f'waited past watchdog {TASK_TIMEOUT}s + grace {GRACE}s: {slow}'

    budget = sum(run.n for run in runs) + sum(attempt.unbilled_failure for attempt in attempts)
    if len(attempts) > budget:
        violations['③'] = f'{len(attempts)} POST attempts for budget {budget}: {[a.behavior for a in attempts]}'

    wording = []
    for run in runs:
        run_settled = [job for job in run.jobs if job.state == 'settled']
        on_node = sum(job.sha256 in delivered for job in run_settled)
        claims = run.status == 'succeeded' or run.history.get('status') == 'succeeded'
        if claims and on_node < run.n:
            wording.append(f'{run.task_id} says succeeded with {on_node}/{run.n} on the node')
        if any(job.sha256 not in delivered for job in run_settled):
            text = json.dumps([run.payload, run.history], ensure_ascii=False)
            if found := [phrase for phrase in _SAFE_WORDING if phrase in text]:
                wording.append(f'{run.task_id} has an undelivered charge but says {found}')
    if wording:
        violations['④'] = wording

    # Only product loggers count: the TestClient's own request log echoes task ids from the URL.
    messages = [record.getMessage() for record in h.caplog.records if not record.name.startswith(('httpx', 'httpcore'))]
    uniques = [re.sub(r'^(project|agent)_(img|vid)_', '', run.task_id)[:8] for run in runs]
    ambiguous = sorted({tag for message in messages for tag in _TAG.findall(message)
                        if not any(unique in tag for unique in uniques)})
    silent = [run.task_id for run, unique in zip(runs, uniques) if not any(unique in message for message in messages)]
    if ambiguous or silent:
        violations['⑤'] = f'log tags {ambiguous} name no task; no line names {silent}'
    return violations


@pytest.mark.parametrize(('fault', 'channel', 'entry', 'known'), _cells())
def test_730_fault_cell(matrix_730, fault, channel, entry, known):
    h, spec = matrix_730, FAULTS[fault]
    limit = TASK_TIMEOUT if channel in spec.get('deadline', ()) else SELF_ENDING_TIMEOUT
    h.monkeypatch.setenv('FIREFLY_IMAGE_GENERATION_TASK_TIMEOUT_SECONDS', str(limit))
    h.monkeypatch.setattr(main, 'PROJECT_AGENT_TASK_TIMEOUT_SECONDS', limit)
    _use_channel(h, channel)
    h.server.reset(**{key: spec[key] for key in ('posts', 'polls', 'downloads', 'refuse') if key in spec})
    if spec.get('big_reference') and channel != 'C4':
        h.refs = [_big_reference(h)]
        if channel == 'C1':
            h.extra['resolution'] = '8k'
    if spec.get('archive_fail'):
        _fail_generated_archives(h)
    runs = {'browser': lambda: _run_browser(h, spec), 'A1': lambda: _run_agent_batch(h),
            'A2': lambda: _matrix_run_adapter(h)}[entry]()
    _drain(h)
    h.server.settle_held()
    violations = _evaluate(h, runs, channel, interleave=spec.get('interleave', False))
    unexpected = {key: value for key, value in violations.items() if key not in known}
    closed = sorted(set(known) - set(violations))
    outcome = [(run.status, str(run.payload.get('error') or run.history.get('error') or '')[:160]) for run in runs]
    assert not unexpected, f'new invariant violations {unexpected}; outcome {outcome}'
    assert not closed, f'gap {closed} ({[known[key] for key in closed]}) is fixed: drop it from KNOWN'
    if violations:
        raise KnownGap(violations)
