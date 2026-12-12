"""#720: soon 原生 NB3 的多图响应，以及网关超时后按客户端任务号取回。

全部离线：generateContent 和查询走 MockTransport，结果图走 loopback 真 socket。
图层用 V1 实测产物的 96px 缩小版（tests/fixtures/native-retrieve-720），524 正文是 V1 实测的 Cloudflare 页（IP 已换成 192.0.2.1）。
"""
import asyncio
import base64
import io
import json
import re
import sqlite3
import threading
import time
from contextlib import closing
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import httpx
import pytest
from PIL import Image

import main
from app import core
from app.routers import api_project_library as apl
from app.services import generation, result_downloads
from app.services import soon_native_recovery as snr
from app.services.generation_failures import (
    GATEWAY_TIMEOUT_MESSAGE, classify_generation_failure, redact_failure_detail, response_failure)
from tests.test_gemini_markdown_project_698 import _HOST, _submit_698, native_markdown_project_698  # noqa: F401
from tests.test_result_download_proxy_682 import _restart, _wait
from tests.test_soon_async_edits_590 import _KEY, _PROMPT, _PROVIDER, soon_edits_590  # noqa: F401
from tests.test_soon_nb3_native_695 import soon_nb3_provider

_FIXTURES = Path(__file__).with_name('fixtures') / 'native-retrieve-720'
_LAYERS = ('part0.jpg', 'part1.png', 'part2.png', 'part3.png')
_MODEL = 'gemini-nano-banana-3'
_TASKS = '/v1/images/tasks/'
_USAGE = '/v1/api-key/usage'
_CLIENT_ID = re.compile(r'ff-[0-9a-f]{32}')
_ASSET_IP = '93.184.216.34'
_GATEWAY_HTML = (_FIXTURES / 'gateway-524.html').read_bytes()


def _layer_bytes():
    return [(_FIXTURES / name).read_bytes() for name in _LAYERS]


def _mime(name):
    return 'image/jpeg' if name.endswith('.jpg') else 'image/png'


def _b64(data):
    return base64.b64encode(data).decode('ascii')


def _draft_png():
    data = io.BytesIO()
    with Image.new('RGB', (64, 64), 'gray') as picture:
        picture.save(data, 'PNG')
    return data.getvalue()


def _layer_urls():
    return [f'https://{_HOST}/{name}' for name in _LAYERS]


def _inline_response():
    # 思考阶段的草图排在最前面；它不是成品，不能占用结果格。
    parts = [{'inlineData': {'mimeType': 'image/png', 'data': _b64(_draft_png())}, 'thought': True},
             {'text': 'Four layers, background first.'}]
    parts += [{'inlineData': {'mimeType': _mime(name), 'data': _b64(data)}}
              for name, data in zip(_LAYERS, _layer_bytes(), strict=True)]
    return {'candidates': [{'content': {'role': 'model', 'parts': parts}, 'finishReason': 'STOP'}]}


def _gateway_timeout(_request):
    return httpx.Response(524, content=_GATEWAY_HTML, headers={
        'content-type': 'text/html; charset=UTF-8', 'retry-after': '120'})


class _LayerOrigin(BaseHTTPRequestHandler):
    def do_GET(self):
        server = self.server
        headers = {key.lower(): value for key, value in self.headers.items()}
        server.hits.append((self.path, headers))
        data = server.images.get(self.path)
        if self.path in server.expire:
            server.expire.discard(self.path)
            data = None
        if data is None or server.unavailable:
            self.send_error(503 if server.unavailable else 404)
            return
        span = re.fullmatch(r'bytes=(\d+)-(\d+)', headers.get('range', ''))
        self.send_response(206 if span else 200)
        self.send_header('Content-Type', _mime(self.path))
        self.send_header('ETag', '"fixture-720"')
        self.send_header('Accept-Ranges', 'bytes')
        if span:
            first, last = map(int, span.groups())
            self.send_header('Content-Range', f'bytes {first}-{last}/{len(data)}')
            data = data[first:last + 1]
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
        except OSError:
            pass

    def log_message(self, *_args):
        pass


@pytest.fixture
def nb3_720(native_markdown_project_698, monkeypatch):
    h = native_markdown_project_698
    h.origin.RequestHandlerClass = _LayerOrigin
    h.origin.images = {f'/{name}': data for name, data in zip(_LAYERS, _layer_bytes(), strict=True)}
    h.origin.expire = set()
    pin_to_origin = core.ensure_public_generation_target

    async def public_target(url, *args, **kwargs):
        # 结果链接过期后按任务号重查 soon；查询走 MockTransport，不需要钉到本地源站。
        if httpx.URL(url).host == 'api.soonstudio.ai':
            return str(url), {}, {}
        return await pin_to_origin(url, *args, **kwargs)

    monkeypatch.setattr(core, 'ensure_public_generation_target', public_target)
    h.post_reply = lambda _request: httpx.Response(200, json=_inline_response())
    h.tasks = ['success']
    h.failure_reason = 'Upstream failed.'
    h.usage = []
    h.queries = []
    h.asset_gets = []
    h.phases = []
    monkeypatch.setattr(snr, 'POLL_INTERVAL_SECONDS', 0.01)
    monkeypatch.setattr(snr, 'MISSING_GRACE_SECONDS', 0.05)
    progress = apl.update_project_image_task_progress

    def record_phase(task_id, phase, **details):
        h.phases.append((phase, list(details.get('candidate_phases') or [])))
        return progress(task_id, phase, **details)

    monkeypatch.setattr(apl, 'update_project_image_task_progress', record_phase)

    def task_reply(task_id):
        state = h.tasks.pop(0) if len(h.tasks) > 1 else h.tasks[0]
        if state == 'interrupt':
            raise asyncio.CancelledError
        if state == 'success':
            urls = _layer_urls()
            return httpx.Response(200, json={'task_id': task_id, 'status': 'SUCCESS', 'status_label': 'Success',
                                             'error': None, 'language': 'en', 'data': {'url': urls[0], 'urls': urls}})
        if state == 'running':
            return httpx.Response(200, json={'task_id': task_id, 'status': 'IN_PROGRESS', 'error': None,
                                             'language': 'en', 'data': None})
        if state == 'missing':
            return httpx.Response(404, json={'task_id': task_id, 'language': 'en', 'error': {
                'type': 'image_task_not_found', 'message': 'Image task not found.'}})
        if state == 'failure':
            return httpx.Response(200, json={'task_id': task_id, 'status': 'FAILURE', 'language': 'en', 'data': None,
                                             'error': {'type': 'generation_failed', 'message': h.failure_reason}})
        return httpx.Response(state, json={'task_id': task_id, 'language': 'en', 'error': {
            'type': 'image_task_result_expired', 'message': 'Image task result expired.'}})

    def receive(request):
        h.calls.append((request.method, request.url))
        if request.url.host == _ASSET_IP:
            # 手动取回直接归档结果链接，走的是图片传输客户端而不是下载队列。
            assert request.method == 'GET' and request.headers['host'] == _HOST
            assert 'authorization' not in request.headers
            name = request.url.path.lstrip('/')
            h.asset_gets.append(name)
            return httpx.Response(200, content=h.origin.images['/' + name], headers={'content-type': _mime(name)})
        assert request.url.host == 'api.soonstudio.ai', request.url
        if request.method == 'POST':
            h.posts.append(request)
            return h.post_reply(request)
        assert request.method == 'GET' and request.headers['authorization'] == f'Bearer {_KEY}'
        assert not request.content
        if request.url.path.startswith(_TASKS):
            task_id = request.url.path[len(_TASKS):]
            h.queries.append(('task', task_id))
            return task_reply(task_id)
        if request.url.path == _USAGE:
            task_id = request.url.params['task_id']
            h.queries.append(('usage', task_id))
            rows = [{**row, 'task_id': task_id} for row in h.usage]
            return httpx.Response(200, json={'object': 'list', 'total': len(rows), 'has_more': False, 'data': rows})
        raise AssertionError(f'unexpected outbound call: {request.method} {request.url}')

    h.receive = receive
    return h


def _client_task_id(h):
    post, = h.posts
    task_id = post.headers['x-studio-task-id']
    assert _CLIENT_ID.fullmatch(task_id), task_id
    assert {task for _kind, task in h.queries} <= {task_id}, 'retrieval must only ask for the posted task'
    return task_id


def _assert_layers(h, task, *, recovered):
    assert task['status'] == 'succeeded', task.get('error')
    layers = _layer_bytes()
    with h.reopen() as reader:
        row = h.history_entry(reader)
        node = reader.find_canvas_node(h.pid, 'result')
        assert row['status'] == 'succeeded' and len(row['outputs']) == len(_LAYERS), row
        assert len(node['images']) == len(_LAYERS), node['images']
        images = {image['asset_id']: image for image in node['images']}
        for output, expected, name in zip(row['outputs'], layers, _LAYERS, strict=True):
            archived = Path(reader.media_record(h.pid, output['asset_id'])['path'])
            assert archived.read_bytes() == expected, name
            if name.endswith('.png'):
                with Image.open(archived) as picture:
                    assert picture.mode == 'RGBA' and picture.getchannel('A').getextrema() == (0, 255), name
            assert (images[output['asset_id']].get('recovered_via') == snr.RECOVERED_VIA) is recovered
        assert (row.get('recovered_via') == snr.RECOVERED_VIA) is recovered
    return row


def _persisted_response_index(h):
    # 票面：response_index 只在内存里排序用，项目、历史和下载队列里都不能落盘。
    # #762：任务先报成功，worker 之后还要 flush 一次（会写 ops.db）。扫描要等 worker 的 future 结束，
    # 之后不再有写入者，读不了任何文件都是真问题，所以不跳过、不吞异常。
    with main.CANVAS_TASK_LOCK:
        worker = main.PROJECT_IMAGE_GENERATION_FUTURES.get(h.task_id)
    if worker is not None:
        worker.result(timeout=15)
    return [path.name for path in Path(h.store.root).rglob('*')
            if path.is_file() and b'response_index' in path.read_bytes()]


def _start(h):
    response = h.client.post(f'/api/project-library/{h.pid}/image-generation-tasks', json={
        'prompt': _PROMPT, 'routing_mode': 'manual', 'provider_id': _PROVIDER, 'model': _MODEL,
        'size': '1024x1024', 'aspect_ratio': '1:1', 'resolution': '1k', 'reference_asset_ids': [],
        'result_node_id': 'result', 'base_revision': h.revision, 'n': 1,
    })
    assert response.status_code == 202, response.text
    h.task_id = response.json()['task_id']


# ---- 响应解析 ----

def test_720_extract_images_skips_thought_and_keeps_identical_layers():
    raw = {'candidates': [{'content': {'parts': [
        {'inlineData': {'mimeType': 'image/png', 'data': 'ZHJhZnQ='}, 'thought': True},
        {'inlineData': {'mimeType': 'image/png', 'data': 'bGF5ZXI='}},
        {'inline_data': {'mime_type': 'image/png', 'data': 'bGF5ZXI='}},
        {'inlineData': {'mimeType': 'image/jpeg', 'data': 'YmFjaw=='}},
    ]}}]}
    images = core.extract_images(raw)
    # 两层像素完全相同（例如两层都是全透明）也是两层，不能合并。
    assert [(image['value'], image['mime_type'], image['response_index']) for image in images] == [
        ('bGF5ZXI=', 'image/png', 0), ('bGF5ZXI=', 'image/png', 1), ('YmFjaw==', 'image/jpeg', 2)]
    assert core.extract_image(raw)['value'] == 'bGF5ZXI='


def test_720_extract_image_never_falls_back_to_a_thought_image():
    raw = {'candidates': [{'content': {'parts': [
        {'inlineData': {'mimeType': 'image/png', 'data': 'ZHJhZnQ='}, 'thought': True}]}}]}
    with pytest.raises(Exception):
        core.extract_image(raw)


def test_720_task_payload_urls_yield_every_layer_in_order():
    urls = _layer_urls()
    raw = {'task_id': 'ff-x', 'status': 'SUCCESS', 'data': {'url': urls[0], 'urls': urls}}
    assert [(image['value'], image['response_index']) for image in core.extract_images(raw)] == [
        (url, index) for index, url in enumerate(urls)]


def test_720_client_task_id_survives_failure_redaction():
    task_id = snr.new_client_task_id()
    assert _CLIENT_ID.fullmatch(task_id), task_id
    # 用户要拿任务号去服务商用量里对账；同样长度的其他连续串仍要抹掉。
    for message in (snr.failed_message(task_id, ''), snr.expired_message(task_id), snr.refunded_message(task_id)):
        assert task_id in redact_failure_detail(message), message
    leaked = 'sk' + '0123456789abcdef' * 2
    assert leaked not in redact_failure_detail(f'{task_id} {leaked} ff-{leaked}')
    assert 'ff-' + '0' * 33 not in redact_failure_detail('ff-' + '0' * 33)


def test_720_response_index_stays_out_of_download_records():
    # 下载队列条目会落盘，下载完就删，只看任务结束后的盘面证明不了它没落过盘。
    # result_metadata 只返回白名单字段，response_index 进不了条目；这里锁住，防止以后改成整份复制。
    urls = ['https://result-720.invalid/0.png', 'https://result-720.invalid/1.png']
    raw = {'task_id': 'ff-' + '0' * 32, 'status': 'SUCCESS', 'data': {'url': urls[0], 'urls': urls}}
    candidate, = [image for image in core.extract_images(raw) if image['response_index'] == 1]
    metadata = result_downloads.result_metadata(candidate, raw, 0.0)
    assert metadata['url'] == urls[1] and 'response_index' not in metadata, metadata


def test_720_retrieval_wording_does_not_assume_a_gateway_timeout():
    # 进入取回的原因还有看门狗断开、5xx、连接重置和服务重启，不能一律说成网关超时。
    for message in (snr.RETRIEVING_LABEL, snr.MISSING_MESSAGE, snr.expired_message('ff-' + '0' * 32),
                    apl.PROJECT_IMAGE_PROGRESS_PHASES['retrieving'][1]):
        assert '网关' not in message, message
    # 节点里一行只放得下十来个字，「不重发、不再扣费」必须在省略号之前，不能靠悬停（#720）。
    assert snr.RETRIEVING_LABEL == '按任务号取回中（不重发、不再扣费）'
    i18n = (Path(__file__).parents[1] / 'static/js/i18n/smart-canvas.js').read_text(encoding='utf-8')
    assert f'"smart.phaseRetrieving": {{ zh: "{snr.RETRIEVING_LABEL}"' in i18n
    css = (Path(__file__).parents[1] / 'static/css/smart-canvas.css').read_text(encoding='utf-8')
    assert re.search(r'\.generation-stage-progress\[data-phase="retrieving"\] \.generation-stage-copy strong\s*\{[^}]*'
                     r'white-space:\s*normal', css), 'retrieving label must wrap instead of hiding behind an ellipsis'


def test_720_gateway_timeout_is_not_advertised_as_retryable():
    failure = classify_generation_failure(_GATEWAY_HTML.decode('utf-8'), 524, {'id': 'soon'})
    assert failure.message == GATEWAY_TIMEOUT_MESSAGE and not failure.retryable
    assert '重试' not in failure.message.replace('不要立即重试', '')


# ---- 直连适配器：无回执、非 soon ----

def _direct(monkeypatch, provider, reply, *, checkpoint=None):
    seen = []

    def upstream(request):
        seen.append(request)
        return reply(request)

    monkeypatch.setattr(generation, '_create_image_transport_client',
                        lambda *a, **k: httpx.AsyncClient(transport=httpx.MockTransport(upstream)))
    monkeypatch.setattr(main, 'get_api_provider_exact', lambda _provider_id: provider)
    monkeypatch.setattr(main, 'provider_env_key_value', lambda *_: 'fake-720-key')

    async def run():
        token = generation.IMAGE_POLL_RECEIPT.set(checkpoint)
        try:
            return await main.generate_ai_image('offline 720', '1K', 'auto', _MODEL, [], provider['id'],
                                                preserve_model=True, image_parameters={'aspect_ratio': '1:1',
                                                                                       'resolution': '1k'})
        finally:
            generation.IMAGE_POLL_RECEIPT.reset(token)

    return seen, run


def test_720_unreceipted_524_keeps_the_html_out_and_is_never_replayed(monkeypatch):
    seen, run = _direct(monkeypatch, soon_nb3_provider(), _gateway_timeout)
    with pytest.raises(httpx.HTTPStatusError) as caught:
        asyncio.run(run())
    request, = seen
    assert request.method == 'POST' and _CLIENT_ID.fullmatch(request.headers['x-studio-task-id'])
    assert response_failure(caught.value.response).uncertain is True


def test_720_other_gemini_gateways_get_no_task_header_and_no_retrieval(monkeypatch):
    receipts = []

    async def checkpoint(*args, **kwargs):
        receipts.append((args, kwargs))

    provider = soon_nb3_provider(base_url='https://gemini-gateway.invalid/v1', model_protocols={_MODEL: 'gemini'})
    seen, run = _direct(monkeypatch, provider, _gateway_timeout, checkpoint=checkpoint)
    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(run())
    request, = seen
    assert request.url.host == 'gemini-gateway.invalid'
    assert not {name for name in request.headers if name.startswith('x-studio-')}
    assert receipts == []


# ---- 项目生图链路 ----

def test_720_inline_layers_skip_the_thought_image(nb3_720):
    h = nb3_720
    _assert_layers(h, _submit_698(h), recovered=False)
    assert h.queries == []
    assert _persisted_response_index(h) == []
    with h.reopen() as reader:
        row = h.history_entry(reader)
    # 对账号不能重新激活已结算的回执。
    assert {item['client_task_id'] for item in row['outputs']} == {_client_task_id(h)}
    assert not row.get('submission_unknown') and not row.get('bound_image_poll')


def test_720_gateway_timeout_retrieves_every_layer_by_client_task_id(nb3_720):
    h = nb3_720
    h.post_reply = _gateway_timeout
    h.tasks = ['running', 'success']
    # 第一层的结果链接下载时已过期：按客户端任务号重查一次拿新链接（V2 实测客户端号和公开号等价）。
    h.origin.expire = {f'/{_LAYERS[0]}'}
    _assert_layers(h, _submit_698(h), recovered=True)
    task_id = _client_task_id(h)
    assert h.queries == [('task', task_id)] * 3
    assert not h.origin.expire
    assert _persisted_response_index(h) == []
    assert ('retrieving', ['retrieving']) in h.phases
    assert all(phase != 'uploading' for phase, _cells in h.phases[h.phases.index(('retrieving', ['retrieving'])):])


def test_720_response_index_scan_waits_for_the_workers_last_write(nb3_720, monkeypatch):
    # #762: the task reports succeeded before its worker's last flush. A full-load shard scanned during that
    # flush's ops.db write; Windows locks ops.db-shm for the writer and read_bytes() raised PermissionError.
    h = nb3_720
    flush = h.store.flush
    writing = threading.Event()

    def flush_then_hold_a_write(project_id, **options):
        result = flush(project_id, **options)
        with main.CANVAS_TASK_LOCK:
            settled = any(task.get('project_id') == project_id and task.get('status') == 'succeeded'
                          for task in main.CANVAS_TASKS.values())
        if settled and not writing.is_set():
            with closing(sqlite3.connect(Path(h.store.root) / project_id / 'ops.db', isolation_level=None)) as db:
                db.execute('BEGIN IMMEDIATE')
                writing.set()
                time.sleep(0.3)
                db.execute('ROLLBACK')
        return result

    monkeypatch.setattr(h.store, 'flush', flush_then_hold_a_write)
    assert _submit_698(h)['status'] == 'succeeded'
    assert writing.wait(5), 'the worker wrote nothing after reporting success'
    assert _persisted_response_index(h) == []


@pytest.mark.parametrize('status', [409, 410])
def test_720_expired_result_reports_the_charge(nb3_720, status):
    h = nb3_720
    h.post_reply = _gateway_timeout
    h.tasks = [status]
    task = _submit_698(h)
    task_id = _client_task_id(h)
    assert task['status'] == 'failed', task
    assert task['error'].count(snr.expired_message(task_id)) == 1, task['error']
    assert not task.get('can_recover') and not task.get('submission_unknown'), task
    assert h.queries == [('task', task_id)]
    with h.reopen() as reader:
        row = h.history_entry(reader)
    # 已扣费但取不回：不能套用 5xx 的重试建议，前端也不能再配「未产生结果」（#730 不变量 ④）。
    assert row['failure'] == {'code': 'RESULT_EXPIRED', 'message': snr.expired_message(task_id), 'hint': ''}, row
    text = json.dumps([task, row], ensure_ascii=False)
    assert not [phrase for phrase in ('可按相同参数重试', '稍后重试', '可以重试', '请重试') if phrase in text], text


def test_720_refunded_usage_is_a_confirmed_retryable_failure(nb3_720):
    h = nb3_720
    h.post_reply = _gateway_timeout
    h.tasks = ['missing']
    h.usage = [{'id': 'pub-720', 'status': 'failed', 'billing_state': 'refunded', 'credits': 0.12}]
    task = _submit_698(h)
    task_id = _client_task_id(h)
    assert task['status'] == 'failed', task
    assert snr.refunded_message(task_id) in task['error'], task['error']
    assert not task.get('can_recover') and not task.get('submission_unknown'), task
    assert h.queries == [('task', task_id), ('usage', task_id)]


_RETRY_WORDING = ('可按相同参数重试', '稍后重试', '可以重试', '可重试', '请重试', '未扣费', '可以直接重新生成')


def _assert_possible_charge(h, task, task_id):
    assert task['status'] == 'failed', task
    assert '可能仍会扣费' in task['error'] and task_id in task['error'], task['error']
    assert not task.get('can_recover') and not task.get('submission_unknown'), task
    with h.reopen() as reader:
        row = h.history_entry(reader)
    # 用量没写退回就不能当「没扣费」：不给重试建议，前端也不能配「未产生结果，无需取回」（裁定 S10-3、#684）。
    assert row['failure']['code'] == 'CHARGE_UNCERTAIN' and row['failure']['hint'] == '', row
    text = json.dumps([task, row], ensure_ascii=False)
    assert not [phrase for phrase in _RETRY_WORDING if phrase in text], text


@pytest.mark.parametrize('usage', [
    {'status': 'failed', 'billing_state': 'settled'},
    {'status': 'failed'},
    {'status': 'error', 'billing_state': 'failed'},
], ids=['settled', 'no-billing-state', 'billing-failed'])
def test_720_failed_usage_without_a_refund_reports_a_possible_charge(nb3_720, usage):
    h = nb3_720
    h.post_reply = _gateway_timeout
    h.tasks = ['missing']
    h.usage = [{'id': 'pub-720', 'credits': 0.12, **usage}]
    task = _submit_698(h)
    task_id = _client_task_id(h)
    _assert_possible_charge(h, task, task_id)
    assert h.queries == [('task', task_id), ('usage', task_id)]


def test_720_failed_usage_still_held_waits_for_the_refund(nb3_720, monkeypatch):
    h = nb3_720
    h.post_reply = _gateway_timeout
    h.tasks = ['missing']
    h.usage = [{'id': 'pub-720', 'status': 'failed', 'billing_state': 'held', 'credits': 0.12}]
    monkeypatch.setattr(snr, 'candidate_deadline', lambda: asyncio.get_running_loop().time() + 0.2)
    task = _submit_698(h)
    task_id = _client_task_id(h)
    assert task['status'] in {'failed', 'timeout'}, task
    # 退款还没落定：保留回执，稍后手动取回时再看用量。
    assert task.get('can_recover'), task
    assert not [phrase for phrase in _RETRY_WORDING if phrase in task['error']], task['error']
    assert snr.REFUND_PENDING_MESSAGE in task['error'], task['error']
    assert len(h.queries) >= 4 and set(h.queries) == {('task', task_id), ('usage', task_id)}


@pytest.mark.parametrize('refunded', [False, True], ids=['no-refund', 'refunded'])
def test_720_task_failure_is_retryable_only_after_a_refund(nb3_720, refunded):
    h = nb3_720
    h.post_reply = _gateway_timeout
    h.tasks = ['failure']
    h.usage = [{'id': 'pub-720', 'status': 'failed', 'billing_state': 'refunded', 'credits': 0.12}] if refunded else []
    task = _submit_698(h)
    task_id = _client_task_id(h)
    if refunded:
        assert task['status'] == 'failed' and snr.refunded_message(task_id) in task['error'], task
    else:
        _assert_possible_charge(h, task, task_id)
    assert h.queries == [('task', task_id), ('usage', task_id)]


@pytest.mark.parametrize('reason', ['Model overloaded, please try again later.', '上游繁忙，请重试。'],
                         ids=['en', 'zh'])
def test_720_provider_reason_is_quoted_and_cannot_flip_the_conclusion(nb3_720, reason):
    # 服务商原文里的「请重试」只能作为引文出现；我们自己的话里只有「可能仍会扣费」这一个结论（#720）。
    h = nb3_720
    h.post_reply = _gateway_timeout
    h.tasks = ['failure']
    h.failure_reason = reason
    task = _submit_698(h)
    task_id = _client_task_id(h)
    assert task['status'] == 'failed' and task_id in task['error'], task
    quote = f'服务商原话：「{reason}」'
    assert task['error'].count(quote) == 1, task['error']
    own = task['error'].replace(quote, '')
    assert own.count('可能仍会扣费') == 1, own
    assert not [phrase for phrase in _RETRY_WORDING if phrase in own] and 'try again' not in own.casefold(), own
    with h.reopen() as reader:
        row = h.history_entry(reader)
    assert row['failure']['code'] == 'CHARGE_UNCERTAIN' and row['failure']['hint'] == '', row


def test_720_failed_message_keeps_the_quote_boundary():
    message = snr.failed_message('ff-' + '0' * 32, '「请重试」')
    assert message.count('「') == message.count('」') == 1, message


def test_720_no_usage_record_keeps_the_receipt(nb3_720):
    h = nb3_720
    h.post_reply = _gateway_timeout
    h.tasks = ['missing']
    task = _submit_698(h)
    task_id = _client_task_id(h)
    assert task['status'] in {'failed', 'timeout'}, task
    assert snr.MISSING_MESSAGE in task['error'], task['error']
    assert task.get('submission_unknown') and task.get('can_recover'), task
    assert len(h.queries) >= 4 and set(h.queries) == {('task', task_id), ('usage', task_id)}


def test_720_still_running_at_the_deadline_can_be_retrieved_manually(nb3_720, monkeypatch):
    h = nb3_720
    h.post_reply = _gateway_timeout
    h.tasks = ['running']
    monkeypatch.setattr(snr, 'candidate_deadline', lambda: asyncio.get_running_loop().time() + 0.2)
    task = _submit_698(h)
    task_id = _client_task_id(h)
    assert task['status'] in {'failed', 'timeout'}, task
    assert snr.STILL_RUNNING_MESSAGE in task['error'], task['error']
    assert task.get('can_recover'), task

    h.tasks = ['success']
    response = h.client.get(f'/api/project-library/{h.pid}/image-generation-tasks/{h.task_id}?recover=1')
    assert response.status_code == 200, response.text
    _assert_layers(h, _wait(h), recovered=True)
    assert len(h.posts) == 1 and h.queries[-1] == ('task', task_id)


def test_720_manual_retrieval_of_an_expired_result_reports_the_charge(nb3_720, monkeypatch):
    h = nb3_720
    h.post_reply = _gateway_timeout
    h.tasks = ['running']
    monkeypatch.setattr(snr, 'candidate_deadline', lambda: asyncio.get_running_loop().time() + 0.2)
    _submit_698(h)
    task_id = _client_task_id(h)

    h.tasks = [410]
    response = h.client.get(f'/api/project-library/{h.pid}/image-generation-tasks/{h.task_id}?recover=1')
    assert response.status_code == 200, response.text
    task = _wait(h)
    assert task['status'] == 'failed' and not task.get('can_recover'), task
    with h.reopen() as reader:
        row = h.history_entry(reader)
    assert snr.expired_message(task_id) in row['error'], row
    assert row['failure']['code'] == 'RESULT_EXPIRED' and row['failure']['hint'] == '', row
    assert len(h.posts) == 1 and h.queries[-1] == ('task', task_id)


def test_720_restart_resumes_retrieval_without_a_second_post(nb3_720):
    h = nb3_720
    h.post_reply = _gateway_timeout
    h.tasks = ['interrupt', 'success']
    _start(h)
    h.forget_browser_worker()
    task_id = _client_task_id(h)
    assert h.queries == [('task', task_id)]

    _restart(h)
    h.read_browser_task(recover=True)
    _assert_layers(h, _wait(h), recovered=True)
    assert len(h.posts) == 1 and h.queries == [('task', task_id)] * 2


def test_720_receipt_that_cannot_be_persisted_blocks_the_paid_post(nb3_720):
    h = nb3_720
    attach = h.store.attach_media_generation_provider_task

    def refuse(project_id, task_id, receipt):
        if any(slot.get('soon_native') for slot in receipt['slots'].values()):
            raise OSError('synthetic receipt persistence failure')
        return attach(project_id, task_id, receipt)

    h.monkeypatch.setattr(h.store, 'attach_media_generation_provider_task', refuse)
    _start(h)
    task = _wait(h)
    assert h.posts == [] and h.queries == []
    assert task['status'] == 'failed' and not task.get('submission_unknown') and not task.get('can_recover'), task
    assert '未发出' in task['error'] and '不会扣费' in task['error'], task['error']
