"""#726: soon 原生生图的看门狗，以及任务截止前先按任务号取回。

生成请求走 loopback 真 socket：httpcore 的 HTTP/1.1 状态机、trace 和连接关闭都是真的，只跳过 TLS 握手。
查询任务和下载结果链接沿用 #720 的离线桩。时限用环境变量缩到秒级。
"""
import asyncio
import json
import logging
import socket
import socketserver
import threading
import time

import httpcore
import httpx
import pytest

import main  # noqa: F401  # apl 按 sys.modules['main'] 找应用入口，必须先于它导入
from app.routers import api_project_library as apl
from app.services import generation
from app.services import soon_native_recovery as snr
from app.services.generation_failures import describe_failure
from tests.test_gemini_markdown_project_698 import (  # noqa: F401
    _CONNECT, _CREATE_CLIENT, _submit_698, native_markdown_project_698,
)
from tests.test_result_download_proxy_682 import _restart, _wait
from tests.test_soon_async_edits_590 import _KEY, _PROMPT, _PROVIDER, soon_edits_590  # noqa: F401
from tests.quiet_server import QuietThreadingTCPServer
from tests.test_soon_native_retrieve_720 import (  # noqa: F401
    _CLIENT_ID, _GATEWAY_HTML, _MODEL, _RETRY_WORDING, _TASKS, _assert_layers, _client_task_id, _gateway_timeout,
    _inline_response, _start, nb3_720,
)

_FIRST_BYTE = 'FIREFLY_SOON_NATIVE_FIRST_BYTE_SECONDS'
_IDLE = 'FIREFLY_SOON_NATIVE_IDLE_SECONDS'
_TASK_TIMEOUT = 'FIREFLY_IMAGE_GENERATION_TASK_TIMEOUT_SECONDS'
_GETADDRINFO = socket.getaddrinfo
_HANG_UP_LIMIT = 20.0
# #727 起，已出图的格子和失败的格子并存时，任务终态是 partial_failed。
_TERMINAL = ('succeeded', 'partial_failed', 'failed', 'timeout', 'cancelled', 'download_failed')
_UPSTREAM_HOSTS = {('api.soonstudio.ai', 443), ('gemini-gateway.invalid', 443)}


class _Gateway(socketserver.BaseRequestHandler):
    """每个连接收一次 POST，按 server.modes 决定怎么回，并记下客户端什么时候挂断。"""

    def handle(self):
        server = self.server
        self.request.settimeout(0.05)
        data = b''
        while b'\r\n\r\n' not in data:
            chunk = self._recv()
            if not chunk:
                return
            data += chunk
        head, _, body = data.partition(b'\r\n\r\n')
        lines = head.decode('latin-1').split('\r\n')
        headers = {name.strip().lower(): value.strip() for name, _, value in (line.partition(':') for line in lines[1:])}
        while len(body) < int(headers.get('content-length') or 0):
            chunk = self._recv()
            if not chunk:
                return
            body += chunk
        with server.lock:
            mode = server.modes.pop(0) if len(server.modes) > 1 else server.modes[0]
            post = {'line': lines[0], 'headers': headers, 'body': body, 'mode': mode, 'closed_after': None}
            server.posts.append(post)
        received = time.monotonic()
        if mode == 'late':
            hung_up = self._hang_up(server.late)
            if hung_up is not None:
                post['closed_after'] = hung_up - received
                return
        if mode == '524':
            self._reply(524, 'A Timeout Occurred', _GATEWAY_HTML, 'text/html; charset=UTF-8')
        elif mode == '500':
            self._reply(500, 'Internal Server Error', b'{"error":{"code":500,"message":"backend error"}}',
                        'application/json')
        elif mode in ('ok', 'late'):
            self._reply(200, 'OK', server.payload, 'application/json')
        elif mode == 'stall':
            # 响应头和开头一小段正文到了，之后一个字节都不再来。
            self._reply(200, 'OK', server.payload, 'application/json', send=1024)
        if mode in ('hold', 'stall'):
            hung_up = self._hang_up(_HANG_UP_LIMIT)
            post['closed_after'] = None if hung_up is None else hung_up - received

    def _reply(self, status, reason, body, content_type, send=None):
        head = (f'HTTP/1.1 {status} {reason}\r\nContent-Type: {content_type}\r\n'
                f'Content-Length: {len(body)}\r\nConnection: close\r\n\r\n').encode('ascii')
        try:
            self.request.sendall(head + (body if send is None else body[:send]))
        except OSError:
            pass

    def _recv(self):
        limit = time.monotonic() + _HANG_UP_LIMIT
        while time.monotonic() < limit and not self.server.stopping:
            try:
                return self.request.recv(65536)
            except socket.timeout:
                continue
            except OSError:
                return b''
        return b''

    def _hang_up(self, seconds):
        limit = time.monotonic() + seconds
        while time.monotonic() < limit and not self.server.stopping:
            try:
                if not self.request.recv(65536):
                    return time.monotonic()
            except socket.timeout:
                continue
            except OSError:
                return time.monotonic()
        return None


class _PlainStream(httpcore.AsyncNetworkStream):
    def __init__(self, stream):
        self.stream = stream

    async def read(self, max_bytes, timeout=None):
        return await self.stream.read(max_bytes, timeout)

    async def write(self, buffer, timeout=None):
        await self.stream.write(buffer, timeout)

    async def aclose(self):
        await self.stream.aclose()

    async def start_tls(self, ssl_context, server_hostname=None, timeout=None):
        return self

    def get_extra_info(self, info):
        return None if info == 'ssl_object' else self.stream.get_extra_info(info)


class _Loopback(httpcore.AsyncNetworkBackend):
    """把上游 443 连接接到本地假网关；跳过 TLS 后线上就是明文 HTTP/1.1。"""

    def __init__(self, address):
        self.address, self.backend = address, httpcore.AnyIOBackend()

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        assert (host, port) in _UPSTREAM_HOSTS, (host, port)
        return _PlainStream(await self.backend.connect_tcp(*self.address, timeout=timeout))

    async def sleep(self, seconds):
        await self.backend.sleep(seconds)


@pytest.fixture
def soon_726(nb3_720, monkeypatch):
    h = nb3_720
    # 事故现场的配置：NB3 显式走 gemini 协议，带参考图也发 generateContent，不转到 images/edits（#591）。
    h.provider.update(model_protocols={_MODEL: 'gemini'})
    gateway = QuietThreadingTCPServer(('127.0.0.1', 0), _Gateway)
    gateway.lock = threading.Lock()
    gateway.posts, gateway.modes = [], ['hold']
    gateway.payload = json.dumps(_inline_response()).encode()
    gateway.late, gateway.stopping = 0.0, False
    h.gateway = gateway
    routed = generation._create_image_transport_client

    def create(provider=None, **options):
        if not str(options.get('target_url') or '').endswith(':generateContent'):
            return routed(provider, **options)
        # 用产品传进来的共享 TLS 上下文（#699）。自己新建的话，每条用例要解析两次 CA 包，满载时共约 1.3 s，
        # 全算进任务预算，2 s 预算的用例会因此变红（#764）。
        transport = httpx.AsyncHTTPTransport(verify=options['verify'], trust_env=False)
        transport._pool = httpcore.AsyncConnectionPool(
            ssl_context=transport._pool._ssl_context, network_backend=_Loopback(gateway.server_address),
            http1=True, http2=False)
        options.update(transport=transport, trust_env=False)
        return _CREATE_CLIENT(provider, **options)

    guard, resolve = socket.socket.connect, socket.getaddrinfo

    def connect(sock, address):
        return (_CONNECT if address == gateway.server_address else guard)(sock, address)

    def getaddrinfo(host, port, *args, **kwargs):
        return (_GETADDRINFO if (host, port) == gateway.server_address else resolve)(host, port, *args, **kwargs)

    monkeypatch.setattr(generation, '_create_image_transport_client', create)
    monkeypatch.setattr(socket.socket, 'connect', connect)
    monkeypatch.setattr(socket, 'getaddrinfo', getaddrinfo)
    monkeypatch.setenv(_FIRST_BYTE, '1')
    monkeypatch.setenv(_IDLE, '1')
    monkeypatch.setenv(_TASK_TIMEOUT, '10')
    monkeypatch.setattr(snr, 'FINAL_QUERY_RESERVE_SECONDS', 3.0)
    thread = threading.Thread(target=gateway.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
    thread.start()
    try:
        yield h
    finally:
        gateway.stopping = True
        gateway.stop()
        thread.join(timeout=3)


def _submit_726(h, *, n=1, references=True):
    response = h.client.post(f'/api/project-library/{h.pid}/image-generation-tasks', json={
        'prompt': _PROMPT, 'routing_mode': 'manual', 'provider_id': _PROVIDER, 'model': _MODEL,
        'size': '1024x1024', 'aspect_ratio': '1:1', 'resolution': '1k',
        'reference_asset_ids': [h.reference['asset_id']] if references else [],
        'result_node_id': 'result', 'base_revision': h.revision, 'n': n,
    })
    assert response.status_code == 202, response.text
    h.task_id = response.json()['task_id']
    return _wait(h, _TERMINAL)


def _posted_task_id(h):
    post, = h.gateway.posts
    task_id = post['headers']['x-studio-task-id']
    assert _CLIENT_ID.fullmatch(task_id), task_id
    assert {task for _kind, task in h.queries} == {task_id}, h.queries
    return post, task_id


def _cell_track(h, index=0):
    track = []
    for _phase, cells in h.phases:
        if len(cells) > index and (not track or track[-1] != cells[index]):
            track.append(cells[index])
    return track


def _use_other_gemini_gateway(h):
    h.provider.update(base_url='https://gemini-gateway.invalid/v1', model_protocols={_MODEL: 'gemini'})


# ---- (a)(b)(c) 三种卡法都进入取回，只发一次 POST ----

def test_726_silent_gateway_is_cut_after_the_body_and_retrieved(soon_726):
    h = soon_726
    started = time.monotonic()
    task = _submit_726(h)
    _assert_layers(h, task, recovered=True)
    post, task_id = _posted_task_id(h)
    assert h.queries == [('task', task_id)]
    # 首字节时限 1 s：假网关看到连接被主动挂断，而不是拖到 10 s 的任务超时。
    assert post['closed_after'] is not None and post['closed_after'] < 4, post['closed_after']
    assert time.monotonic() - started < 8
    track = _cell_track(h)
    retrieving = track.index('retrieving')
    assert 'uploading' in track[:retrieving], track
    # 请求体写完、等响应头的这段时间，格子显示「模型生成」，不是「上传」。
    assert track[retrieving - 1] == 'provider_generating', track
    assert 'uploading' not in track[retrieving:], track


def test_726_stalled_body_is_cut_and_retrieved(soon_726):
    h = soon_726
    h.gateway.modes = ['stall']
    task = _submit_726(h)
    _assert_layers(h, task, recovered=True)
    post, task_id = _posted_task_id(h)
    assert h.queries == [('task', task_id)]
    assert post['closed_after'] is not None and post['closed_after'] < 4, post['closed_after']


def test_726_gateway_524_over_a_real_socket_is_retrieved(soon_726):
    h = soon_726
    h.gateway.modes = ['524']
    h.tasks = ['running', 'success']
    task = _submit_726(h)
    _assert_layers(h, task, recovered=True)
    _post, task_id = _posted_task_id(h)
    assert h.queries == [('task', task_id)] * 2


def test_726_task_deadline_comes_first_and_still_retrieves_once(soon_726, monkeypatch):
    h = soon_726
    # 看门狗时限比任务截止长：截止前 3 s（留给最后一次查询）先断开，再按任务号查一次。
    monkeypatch.setenv(_FIRST_BYTE, '60')
    monkeypatch.setenv(_IDLE, '60')
    monkeypatch.setenv(_TASK_TIMEOUT, '6')
    monkeypatch.setattr(snr, 'FINAL_QUERY_RESERVE_SHARE', 1.0)
    task = _submit_726(h)
    _assert_layers(h, task, recovered=True)
    post, task_id = _posted_task_id(h)
    assert h.queries == [('task', task_id)]
    assert post['closed_after'] is not None and 1.5 < post['closed_after'] < 5, post['closed_after']


# 2 s 任务预算是产品按墙钟算的截止点，保存结果也算在内；和别的用例抢核时会超（#764：efb6a3a0 的全量里红在
# saving 阶段，单跑 5/5 绿）。所以单独串行跑，不放宽预算：放宽了就测不到「预算比预留还短」这个场景。
@pytest.mark.solo
def test_726_short_task_budget_still_takes_a_fast_response(soon_726, monkeypatch):
    h = soon_726
    # 任务只有 2 s，比 3 s 的预留还短：截止点不能落在发送之前，把立刻就回来的响应断掉。
    monkeypatch.setenv(_TASK_TIMEOUT, '2')
    h.gateway.modes = ['ok']
    task = _submit_726(h)
    _assert_layers(h, task, recovered=False)
    post, = h.gateway.posts
    assert post['closed_after'] is None and h.queries == []


# ---- 没有回执的入口：看门狗照样断开，但结果只能标成不明 ----

def test_726_watchdog_without_a_receipt_reports_a_possible_charge(soon_726, monkeypatch):
    h = soon_726
    monkeypatch.setattr(main, 'get_api_provider_exact', lambda _provider_id: h.provider)

    async def run():
        token = generation.IMAGE_POLL_RECEIPT.set(None)
        try:
            return await main.generate_ai_image(_PROMPT, '1K', 'auto', _MODEL, [], h.provider['id'],
                                                preserve_model=True, image_parameters={'aspect_ratio': '1:1',
                                                                                       'resolution': '1k'})
        finally:
            generation.IMAGE_POLL_RECEIPT.reset(token)

    with pytest.raises(Exception) as caught:
        asyncio.run(run())
    post, = h.gateway.posts
    task_id = post['headers']['x-studio-task-id']
    assert _CLIENT_ID.fullmatch(task_id), task_id
    # 没有回执就不能取回：只发这一次 POST，一次查询都没有。
    assert h.queries == []
    assert post['closed_after'] is not None and post['closed_after'] < 4, post['closed_after']
    policy = describe_failure(caught.value, h.provider)
    failure = policy['failure']
    assert failure['code'] == snr.CHARGE_UNCERTAIN and not policy['replay_safe'], policy
    assert '结果不明' in failure['message'] and '可能已扣费' in failure['message'] and task_id in failure['message']
    assert not [word for word in _RETRY_WORDING if word in failure['message'] + failure['hint']], failure


# ---- 按格上报阶段只对 soon 原生；其他服务商的进度细节原样上报 ----

def test_726_other_providers_keep_their_progress_details(soon_726, monkeypatch):
    h = soon_726
    _use_other_gemini_gateway(h)
    h.gateway.modes = ['ok']
    reports, routed, update = [], apl.run_routed_image_candidate, apl.update_project_image_task_progress

    async def run_routed(*args, progress_callback=None, **kwargs):
        # fal 排队时适配器发的就是这一组（generation.py 的 fal 轮询）。
        progress_callback('provider_generating', queue_position=2, fal_status='IN_QUEUE')
        return await routed(*args, progress_callback=progress_callback, **kwargs)

    def record(task_id, phase, **details):
        reports.append((phase, details))
        return update(task_id, phase, **details)

    monkeypatch.setattr(apl, 'run_routed_image_candidate', run_routed)
    monkeypatch.setattr(apl, 'update_project_image_task_progress', record)
    _assert_layers(h, _submit_726(h, references=False), recovered=False)
    assert ('provider_generating', {'queue_position': 2, 'fal_status': 'IN_QUEUE'}) in reports, reports


# ---- 日志串联：取回和逐格结局都能按 gen-task 号和客户端任务号对上 ----

def test_726_logs_chain_the_task_cell_and_client_task(soon_726, monkeypatch, caplog):
    h = soon_726
    h.tasks = ['running']
    monkeypatch.setenv(_TASK_TIMEOUT, '4')
    caplog.set_level(logging.WARNING)
    task = _submit_726(h, references=False)
    assert task['status'] != 'succeeded', task
    post, = h.gateway.posts
    task_id = post['headers']['x-studio-task-id']
    recovering = [record.getMessage() for record in caplog.records if record.name == snr.logger.name]
    assert any(line.startswith(f'[gen-task {h.task_id}] candidate 0:') and task_id in line
               and ' at phase provider_generating' in line for line in recovering), recovering
    cells = [record.getMessage() for record in caplog.records
             if record.name == apl.logger.name and '] candidate ' in record.getMessage()]
    assert any(line.startswith(f'[gen-task {h.task_id}] candidate 0 (upstream task {task_id}) ')
               and ' at phase retrieving,' in line for line in cells), cells
    assert _KEY not in caplog.text and _PROMPT not in caplog.text


def _reopen_lines(caplog):
    return [record.getMessage() for record in caplog.records
            if record.name == snr.logger.name and ' retrieval of client task ' in record.getMessage()]


def test_726_restart_retrieval_logs_the_task_cell_and_client_task(nb3_720, caplog):
    h = nb3_720
    h.post_reply = _gateway_timeout
    h.tasks = ['interrupt', 'success']
    _start(h)
    h.forget_browser_worker()
    task_id = _client_task_id(h)
    caplog.set_level(logging.WARNING, logger=snr.logger.name)
    caplog.clear()
    _restart(h)
    h.read_browser_task(recover=True)
    _assert_layers(h, _wait(h), recovered=True)
    assert any(line.startswith(f'[gen-task {h.task_id}] candidate 0: ') and 'restart' in line and task_id in line
               for line in _reopen_lines(caplog)), caplog.text


def test_726_manual_retrieval_logs_its_outcome(nb3_720, monkeypatch, caplog):
    h = nb3_720
    h.post_reply = _gateway_timeout
    h.tasks = ['running']
    monkeypatch.setattr(snr, 'candidate_deadline', lambda: asyncio.get_running_loop().time() + 0.2)
    _submit_698(h)
    task_id = _client_task_id(h)
    caplog.set_level(logging.WARNING, logger=snr.logger.name)
    caplog.clear()
    h.tasks = ['success']
    response = h.client.get(f'/api/project-library/{h.pid}/image-generation-tasks/{h.task_id}?recover=1')
    assert response.status_code == 200, response.text
    _assert_layers(h, _wait(h), recovered=True)
    lines = _reopen_lines(caplog)
    # #752：任务外的手动取回也要带 project_img 任务号，和提交、断开时的日志用同一个 grep 串起来。
    assert any(line.startswith(f'[gen-task {h.task_id}] candidate 0 ') and 'manual' in line and task_id in line
               and line.endswith(': completed') for line in lines), caplog.text
    assert _KEY not in caplog.text and _PROMPT not in caplog.text


def test_752_manual_retrieval_logs_a_failed_query(nb3_720, monkeypatch, caplog):
    h = nb3_720
    h.post_reply = _gateway_timeout
    h.tasks = ['running']
    monkeypatch.setattr(snr, 'candidate_deadline', lambda: asyncio.get_running_loop().time() + 0.2)
    _submit_698(h)
    task_id = _client_task_id(h)
    answer = h.receive

    def broken_query(request):
        if request.method == 'GET' and request.url.path.startswith(_TASKS):
            raise OSError('synthetic local socket failure')
        return answer(request)

    h.receive = broken_query
    caplog.set_level(logging.WARNING, logger=snr.logger.name)
    caplog.clear()
    response = h.client.get(f'/api/project-library/{h.pid}/image-generation-tasks/{h.task_id}?recover=1')
    assert response.status_code == 200, response.text
    lines = _reopen_lines(caplog)
    assert any(line.startswith(f'[gen-task {h.task_id}] candidate 0 ') and task_id in line
               and line.endswith(' raised OSError') for line in lines), caplog.text
    assert 'synthetic local socket failure' not in caplog.text and _KEY not in caplog.text
    assert len(h.posts) == 1


# ---- 不能更糟：卡住的那格不再拖垮已经出图的兄弟格 ----

def test_726_stalled_sibling_keeps_the_finished_layers(soon_726):
    h = soon_726
    h.gateway.modes = ['ok', 'hold']
    h.tasks = ['running']
    task = _submit_726(h, n=2, references=False)
    assert len(h.gateway.posts) == 2
    stalled, = [post for post in h.gateway.posts if post['mode'] == 'hold']
    assert stalled['closed_after'] is not None and stalled['closed_after'] < 4
    assert {task_id for _kind, task_id in h.queries} == {stalled['headers']['x-studio-task-id']}
    with h.reopen() as reader:
        row = h.history_entry(reader)
        node = reader.find_canvas_node(h.pid, 'result')
    assert task['status'] == 'partial_failed' and task.get('can_recover'), task
    assert len(row['outputs']) == 4 and len(node['images']) == 4, (row, node['images'])
    assert snr.STILL_RUNNING_MESSAGE in json.dumps(row, ensure_ascii=False), row


# ---- 对照：其他 Gemini 网关的超时不变 ----

def test_726_other_gemini_gateways_keep_their_read_timeout(soon_726):
    h = soon_726
    _use_other_gemini_gateway(h)
    # 2.5 s 才回响应头，远超 1 s 的看门狗时限；非 soon 通道不能被它截断。
    h.gateway.modes, h.gateway.late = ['late'], 2.5
    task = _submit_726(h, references=False)
    _assert_layers(h, task, recovered=False)
    post, = h.gateway.posts
    assert post['line'] == f'POST /v1beta/models/{_MODEL}:generateContent HTTP/1.1'
    assert not any(name.startswith('x-studio-') for name in post['headers'])
    assert post['closed_after'] is None and h.queries == []


# ---- 任务超时时逐格记一行 WARNING ----

def test_726_task_timeout_logs_every_candidate(soon_726, monkeypatch, caplog):
    h = soon_726
    _use_other_gemini_gateway(h)
    h.gateway.modes = ['500', 'hold']
    monkeypatch.setenv(_TASK_TIMEOUT, '3')
    caplog.set_level(logging.WARNING, logger=apl.logger.name)
    task = _submit_726(h, n=2, references=False)
    assert task['status'] == 'timeout', task
    lines = sorted(record.getMessage() for record in caplog.records
                   if record.name == apl.logger.name and '] candidate ' in record.getMessage())
    assert [line.split('] candidate ')[1][:1] for line in lines] == ['0', '1'], lines
    assert all(line.startswith(f'[gen-task {h.task_id}]') for line in lines), lines
    timed_out = [line for line in lines if 'ImageGenerationTaskTimeout' in line]
    failed = [line for line in lines if line.endswith('HTTP 500')]
    assert len(timed_out) == 1 and timed_out[0].endswith('HTTP -') and len(failed) == 1, lines
    assert all(' at phase provider_generating,' in line for line in lines), lines
    assert _KEY not in caplog.text and _PROMPT not in caplog.text
