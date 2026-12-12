"""#720/#729：soon 原生和异步图片请求被网关截断后，按客户端任务号取回结果。

soon 前面的 Cloudflare 约 125 s 收不到响应头就回 524，但上游照样生成、照样扣费，结果只在 soon 保留几小时。
所以提交时自己带上 `X-Studio-Task-Id`，回执先落盘；之后只发 GET 取回。重复 POST 会新建一次计费生成。
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import secrets
import time
from contextlib import asynccontextmanager
from contextvars import ContextVar

import httpx
from fastapi import HTTPException

from app.core import extract_images, extract_task_id, image_task_status, strip_auth_scheme
from app.services import generation

from .generation_failures import (
    ImageSubmitNotSent, UpstreamImageFailure, has_image_acceptance_evidence, redact_failure_detail,
)
from .image_transport import image_upload_watch, shared_tls_context
from .project_history_settlement import image_candidate_timeout

logger = logging.getLogger(__name__)
# 前两项用于逐格日志和用量核对；项目 ID 只参与来源前缀摘要，不上送明文。
LOG_SCOPE = ContextVar('soon_native_log_scope', default=None)

ORIGIN = 'https://api.soonstudio.ai'
CLIENT_TASK_HEADER = 'X-Studio-Task-Id'
RECOVERED_VIA = 'soon_task'
# 用量记录比提交晚几秒才出现（V1 实测 8 s），连续这么久都查不到才算没有记录。
MISSING_GRACE_SECONDS = 60.0
POLL_INTERVAL_SECONDS = 10.0
# 留给最后一次查询和失败终态落盘的时间，避免候选超时先到，把可取回的结果说成「无法确认」。
FINAL_QUERY_RESERVE_SECONDS = 30.0
# 候选剩余时间不足 4 倍预留时（任务超时被调小、413 降档重提用掉了大半时间），只留剩余的这一份；
# 否则截止点落在发送之前，请求体一写完就被断开，几秒内就会回来的正常响应也只能改走取回（#730 d14-C1）。
FINAL_QUERY_RESERVE_SHARE = 0.25
QUERY_TIMEOUT = httpx.Timeout(connect=10.0, read=20.0, write=10.0, pool=10.0)
# 状态连续认不出这么多次就停；停了仍可手动取回。
_UNRECOGNIZED_LIMIT = 3
# 这些错误发生时请求体还没写完，上游不可能开始生成。
_UNSENT_ERRORS = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, httpx.WriteError, httpx.WriteTimeout)
# #726 看门狗。150 s 高于网关 524 的约 125 s（Cloudflare 等不到源站响应头就回 524，V1 第 2 次 127.1 s 收到）：
# 正常响应的响应头不会晚于 524，请求体写完 150 s 还没有响应头只能是连接卡死（#726 现场：ESTABLISHED、0 I/O，
# 挂到 1800 s 硬超时）。不按分辨率分档：最慢的 B4 原生 8K 在发出后约 66 s 就收到响应头，F1b 1K 全程 93.8 s。
FIRST_BYTE_SECONDS = 150.0
# 响应头在生成结束后才到，正文随后连续推送；B4 的 36.6 MB 正文推了约 93 s。按块重新计时，
# 所以大图下载慢不会误判；连续 120 s 一个字节都没有才当作卡死。
IDLE_SECONDS = 120.0
FIRST_BYTE_ENV = 'FIREFLY_SOON_NATIVE_FIRST_BYTE_SECONDS'
IDLE_ENV = 'FIREFLY_SOON_NATIVE_IDLE_SECONDS'
# #744：请求体连续这么久没有写出任何一块（≤ 64 KiB）才算上传卡死；按进展计时，大图慢传几分钟也不会误断。
# 比 120 s 写超时短一半、比 30 s 更能容忍慢网；是初始建议值，不是实测分位数。
UPLOAD_STALL_SECONDS = 60.0
UPLOAD_STALL_ENV = 'FIREFLY_SOON_NATIVE_UPLOAD_STALL_SECONDS'
_UPLOAD_STALLED = 'request body stalled'

# 进入取回的原因还有看门狗断开、其他 5xx、连接重置和服务重启，文案不能一律说成网关超时。
# 节点里一行只放得下十来个字，「不重发、不再扣费」不能落到省略号后面只靠悬停才看得到。
RETRIEVING_LABEL = '按任务号取回中（不重发、不再扣费）'
MISSING_MESSAGE = '没有查到这次请求的任务记录，无法确认是否扣费。请到服务商用量里核对后再决定是否重试。'
STILL_RUNNING_MESSAGE = '服务商还在生成，已经超过等待时限。可以稍后点「重新取回」。'
REFUND_PENDING_MESSAGE = '上游生成失败，但服务商还没有退回这次的费用，可能仍会扣费。可以稍后点「重新取回」查看退款结果。'
# 失败分类：生成失败或取不回，但已经或可能扣费。重试会再扣一次，所以不给重试建议。
RESULT_EXPIRED = 'RESULT_EXPIRED'
CHARGE_UNCERTAIN = 'CHARGE_UNCERTAIN'


def refunded_message(task_id):
    return f'上游生成失败，服务商用量显示已退回（任务 {task_id}）。可以重试。'


def expired_message(task_id):
    return f'结果已过期，取不回了。这次已扣费（任务 {task_id}），可以在服务商用量里核对。'


def failed_message(task_id, reason):
    # 只有用量写明 refunded 才算没扣费（同 #684）；其余失败一律按可能扣费说。
    # 服务商原文可能带「请重试」，只能作为引文出现，否则会和「可能仍会扣费」读成两个相反的结论；
    # 原文里的直角引号换掉，引文边界才不会被它截断。
    quote = reason.replace('「', '“').replace('」', '”') if reason else ''
    quote = f'服务商原话：「{quote}」。' if quote else ''
    return (f'上游生成失败（任务 {task_id}）。{quote}服务商用量没有显示已退回，这次可能仍会扣费，'
            '请先到服务商用量里核对。')


def upload_stalled_not_sent(seconds):
    return f'上传卡住：连续 {seconds:g} 秒没有写出数据，已主动断开。请求没有完整发出，未提交给服务商，可以重试。'


def stalled_without_receipt(task_id):
    """看门狗断开时请求已送达，但这个入口没有落盘回执，不能按任务号取回；只能如实标成结果不明。

    不带 upstream_task_id：没有回执的任务号不能让任何取回路径接手，号只写进文案供用户对账。
    """
    error = UpstreamImageFailure(
        '请求已送达服务商，但结果迟迟没有传回来，连接已主动断开。这个入口没有保存任务回执，无法自动取回；'
        f'结果不明，可能已扣费（任务 {task_id}）。请先到服务商用量里核对，不要立即重新生成。',
        uncertain=True)
    error.charge_failure_code = CHARGE_UNCERTAIN
    return error


def watchdog_seconds(name, default):
    """看门狗时限可用环境变量调小（离线测试用秒级）；非法值或非正数按默认值。"""
    try:
        value = float(os.environ.get(name) or default)
    except ValueError:
        return default
    return value if value > 0 else default


class SoonResponseStalled(httpx.ReadTimeout):
    """请求体已送达（或末块已交出、可能已送达），但写完、响应头或正文迟迟不来；连接已主动断开，结果只能按任务号取回。

    延用 ReadTimeout 子类，让调用方按「可能已提交」取回或报结果不明，不会当成未发出。
    """


class _ObservedBody(httpx.AsyncByteStream):
    def __init__(self, stream, touch, progress, total):
        self.stream, self.touch = stream, touch
        self.progress, self.total = progress, total

    async def __aiter__(self):
        received = 0
        async for chunk in self.stream:
            if chunk:
                if self.touch is not None:
                    self.touch()
                if self.progress is not None:
                    # Content-Length 是解压前的实体长度，不是 JSON 解码后的长度或图片大小。
                    received += len(chunk)
                    self.progress('receiving', native_response=True, bytes_done=received, bytes_total=self.total)
            yield chunk

    async def aclose(self):
        await self.stream.aclose()


async def read_native_response(response, progress=None, *, idle=None):
    try:
        if idle is not None:
            idle()
        # 413/网关错误正文不是图片结果，仍由原来的重试和按号取回逻辑裁决。
        total = 0
        if progress is not None and 200 <= response.status_code < 300:
            length = response.headers.get('content-length', '').strip()
            if len(length) <= 18 and length.isascii() and length.isdecimal():
                total = int(length)
        else:
            progress = None
        response.stream = _ObservedBody(response.stream, idle, progress, total)
        await response.aread()
        return response
    except BaseException:
        await response.aclose()
        raise


def is_soon_native_endpoint(url):
    try:
        target = httpx.URL(str(url or ''))
    except (httpx.InvalidURL, TypeError, ValueError):
        return False
    return target.scheme == 'https' and target.host == 'api.soonstudio.ai' and target.port is None


def async_image_endpoint(url, path):
    try:
        target = httpx.URL(url)
    except (httpx.InvalidURL, TypeError, ValueError):
        return None
    if (is_soon_native_endpoint(target) and not (target.userinfo or target.fragment)
            and target.raw_path.partition(b'?')[0] == path):
        return str(target.copy_set_param('async', 'true'))
    return None


def output_task_ids(slot, raw):
    """对账只认本槽的预写号，不能把响应中的任意字段变成下一次取回的凭据。"""
    if slot.get('soon_runware') and slot.get('task_id'):
        # Runware 对账和查询使用同一个 taskUUID，不另造请求头。
        return {'client_task_id': slot['task_id']}
    client = slot.get('client_task_id') or (slot.get('task_id') if slot.get('soon_native') else None)
    if not client:
        return {}
    upstream = slot.get('task_id')
    if upstream == client and isinstance(raw, dict):
        upstream = extract_task_id(raw)
    ids = {'client_task_id': client}
    if isinstance(upstream, str) and upstream != client and re.fullmatch(r'[A-Za-z0-9_.:-]{1,256}', upstream):
        ids['upstream_task_id'] = upstream
    return ids


def record_archived_task_ids(item, ids, project_task, candidate):
    if ids:
        item.update(ids)
        logger.info('[gen-task %s] candidate %s archived asset=%s client_task_id=%s upstream_task_id=%s',
                    project_task, candidate, item['asset_id'], ids['client_task_id'], ids.get('upstream_task_id', '-'))


def billing_prefix(project_id):
    # 只供核账时区分来源，不是回执。共用密钥时不能把机器名和项目 ID 明文交给服务商。
    host = os.environ.get('COMPUTERNAME') or (os.uname().nodename if hasattr(os, 'uname') else '')
    return 'ff-' + hashlib.sha256(f'{host}\0{project_id}'.encode()).hexdigest()[:10]


def new_client_task_id():
    # 保持 soon 已验证且 generation_failures._CLIENT_TASK_ID 放行的 ff- + 32 hex 形状。
    scope = LOG_SCOPE.get()
    if scope and len(scope) > 2:
        return billing_prefix(scope[2]) + secrets.token_hex(11)
    return 'ff-' + secrets.token_hex(16)


def _authorization(headers):
    lowered = {str(key).lower(): value for key, value in (headers or {}).items()}
    if lowered.get('authorization'):
        return lowered['authorization']
    # 服务商协议设成 gemini 时提交头是 x-goog-api-key；soon 的查询接口只认 Bearer。
    key = lowered.get('x-goog-api-key')
    return f'Bearer {key}' if key else ''


def query_headers(headers):
    """链接过期重取等通用查询入口用：去掉 x-goog-api-key，换成 soon 任务接口实测认的 Bearer（V2）。"""
    authorization = _authorization(headers)
    kept = {key: value for key, value in (headers or {}).items()
            if str(key).lower() not in {'authorization', 'x-goog-api-key'}}
    return {**kept, 'Authorization': authorization} if authorization else kept


def _confirmed_failure(message, task_id, *, refunded=False, charge=None):
    error = HTTPException(status_code=502, detail=message)
    error.provider_confirmed_failure = True
    error.upstream_task_id = task_id
    error.soon_native_retrieval = True
    # 只有用量明确显示已退回，才能把批次里的这一格当作「没扣费、可补生成」。
    error.charge_refunded = refunded
    # 已扣费或可能扣费：失败分类要单独标出，不能按 502 套「可按相同参数重试」。
    error.charge_failure_code = charge
    return error


def _unknown(message, task_id):
    error = HTTPException(status_code=504, detail=message or '无法确认服务商是否已完成生成，可能已扣费；系统不会自动重发。')
    error.submission_unknown = True
    error.upstream_task_id = task_id
    error.soon_native_retrieval = True
    if message:
        # 项目生图的失败终态默认用通用「无法确认」，这里的结论更具体，要原样显示。
        error.unknown_detail = message
    return error


def _task_json(response):
    try:
        body = response.json()
    except ValueError:
        return None
    return body if isinstance(body, dict) else None


def _reason(body, sensitive):
    error = (body or {}).get('error')
    text = error.get('message') if isinstance(error, dict) else error
    if not isinstance(text, str) or not text.strip():
        return ''
    return redact_failure_detail(text.strip(), sensitive=sensitive)[:200]


async def _usage_outcome(client, task_id, auth):
    try:
        response = await client.get(f'{ORIGIN}/v1/api-key/usage', params={'task_id': task_id, 'days': 1},
                                    headers=auth, follow_redirects=False, timeout=QUERY_TIMEOUT)
    except httpx.HTTPError:
        return 'retry', None
    if response.status_code != 200:
        return ('denied', None) if response.status_code in (401, 403) else ('retry', None)
    rows = (_task_json(response) or {}).get('data')
    if not isinstance(rows, list):
        return 'unrecognized', None
    rows = [row for row in rows if isinstance(row, dict) and task_id in (row.get('task_id'), row.get('id'))]
    if not rows:
        return 'missing', None
    row = rows[0]
    billing = str(row.get('billing_state') or '').strip().lower()
    if billing == 'refunded':
        return 'refunded', None
    if str(row.get('status') or '').strip().lower() in {'failed', 'error'}:
        # soon 文档：status 和计费状态各自独立。held/pending 是退款还没落定，接着等；
        # settled、缺字段、billing failed 都证明不了没扣费。
        return ('refund_pending', None) if billing in {'held', 'pending'} else ('failed', '')
    # held/pending 是还在生成；settled 但任务接口还没建好也只能等。
    return 'running', None


async def query(client, task_id, headers):
    """对原任务做一次只读查询，返回 (结论, 负载)。

    先查 `/v1/images/tasks/{客户端任务号}`（V2 实测它认客户端号）；404 再查用量，区分没记录、还在生成、已退回。
    """
    authorization = _authorization(headers)
    if not authorization:
        return 'denied', None
    auth = {'Authorization': authorization}
    sensitive = (authorization, strip_auth_scheme(authorization))
    try:
        response = await client.get(f'{ORIGIN}/v1/images/tasks/{task_id}', headers=auth, follow_redirects=False,
                                    timeout=QUERY_TIMEOUT)
    except httpx.HTTPError:
        return 'retry', None
    status = response.status_code
    if status in (409, 410):
        # 409 image_task_result_unavailable / 410 image_task_result_expired：任务做完了，结果已被清掉。
        return 'expired', None
    if status == 404:
        return await _usage_outcome(client, task_id, auth)
    if status != 200:
        return ('denied', None) if status in (401, 403) else ('retry', None)
    body = _task_json(response)
    # #590 的异步回包也可能把状态和图片都包在 data 里。
    state = image_task_status(body).strip() or str((body or {}).get('status') or '').strip().upper()
    if state == 'SUCCESS':
        try:
            extract_images(body)
        except HTTPException:
            return 'unrecognized', None
        return 'completed', body
    if state in {'FAILURE', 'FAILED', 'ERROR', 'CANCELLED'}:
        # 任务失败不等于没扣费，退没退要看用量。
        billing, _ = await _usage_outcome(client, task_id, auth)
        if billing in {'refunded', 'refund_pending', 'retry'}:
            return billing, None
        if billing == 'running':
            return 'refund_pending', None
        return 'failed', _reason(body, sensitive)
    return ('running', None) if state else ('unrecognized', None)


async def poll_task(client, task_id, headers, *, deadline, progress_callback=None):
    """只读轮询到有结论为止。`deadline` 是事件循环时钟上的绝对时间；至少查一次。"""
    loop = asyncio.get_running_loop()
    missing_since = None
    unrecognized = 0
    while True:
        if callable(progress_callback):
            try:
                progress_callback('retrieving')
            except Exception:
                pass
        outcome, value = await query(client, task_id, headers)
        now = loop.time()
        if outcome == 'completed':
            return value
        if outcome == 'failed':
            raise _confirmed_failure(failed_message(task_id, value), task_id, charge=CHARGE_UNCERTAIN)
        if outcome == 'refunded':
            raise _confirmed_failure(refunded_message(task_id), task_id, refunded=True)
        if outcome == 'expired':
            # 结果已确定取不回，不留回执；文案写明已扣费。
            raise _confirmed_failure(expired_message(task_id), task_id, charge=RESULT_EXPIRED)
        if outcome == 'denied':
            raise _unknown('', task_id)
        if outcome == 'missing':
            missing_since = now if missing_since is None else missing_since
            if now - missing_since >= MISSING_GRACE_SECONDS:
                raise _unknown(MISSING_MESSAGE, task_id)
        elif outcome in {'running', 'refund_pending'}:
            missing_since = None
        unrecognized = unrecognized + 1 if outcome == 'unrecognized' else 0
        if unrecognized >= _UNRECOGNIZED_LIMIT:
            raise _unknown('', task_id)
        delay = min(POLL_INTERVAL_SECONDS, deadline - now)
        if delay <= 0:
            raise _unknown({'running': STILL_RUNNING_MESSAGE, 'refund_pending': REFUND_PENDING_MESSAGE,
                            'missing': MISSING_MESSAGE}.get(outcome, ''), task_id)
        await asyncio.sleep(delay)


@asynccontextmanager
async def query_client(provider):
    async with generation._create_image_transport_client(
        provider, client_factory=httpx.AsyncClient, phase_tag='poll', max_upload_retries=0,
        timeout=QUERY_TIMEOUT, target_url=ORIGIN, direct=generation.load_upstream_direct(),
        verify=await shared_tls_context(),
    ) as client:
        yield client


async def retrieve(provider, task_id, headers, *, deadline, progress_callback=None):
    async with query_client(provider) as client:
        return await poll_task(client, task_id, headers, deadline=deadline, progress_callback=progress_callback)


def candidate_deadline():
    """候选超时之前留出最后一次查询的时间；没有候选计时器时按通用轮询上限。"""
    loop = asyncio.get_running_loop()
    timer = image_candidate_timeout.get()
    when = timer.when() if timer is not None else None
    if when is None:
        return loop.time() + generation.RESPONSES_POLL_MAX_SECONDS
    return when - _query_reserve(when - loop.time())


def _query_reserve(remaining):
    return min(FINAL_QUERY_RESERVE_SECONDS, max(0.0, remaining) * FINAL_QUERY_RESERVE_SHARE)


class NativeSubmit:
    """每次 POST 用新的客户端任务号，回执落盘后才发。

    413 降档重提也走这里，每次都换号，旧号随即被新回执覆盖。
    """

    def __init__(self, client, provider, model, progress_callback=None, *, soon_reference_edit=False, native_progress=False):
        self.native_progress = native_progress
        self.soon_reference_edit = soon_reference_edit
        self.client = client
        self.provider = provider
        self.model = model
        self.progress_callback = progress_callback
        checkpoint = generation.IMAGE_POLL_RECEIPT.get()
        self.checkpoint = checkpoint if callable(checkpoint) else None
        self.task_id = ''
        self.headers = {}
        self.retract = None
        self.body_sent = False
        self.headers_received = False
        self.traced = False
        self.deadline = None

    @property
    def receipted(self):
        return self.retract is not None

    @property
    def phase(self):
        if self.headers_received:
            return 'receiving'
        return 'provider_generating' if self.body_sent else 'uploading'

    async def withdraw(self):
        """上游已给出确定结论（显式拒绝、或 200 但没有图）时撤回回执，免得失败记录被当成可取回。"""
        retract, self.retract = self.retract, None
        if retract is not None:
            await retract()

    async def send(self, request):
        self.task_id = new_client_task_id()
        request.headers[CLIENT_TASK_HEADER] = self.task_id
        self.headers = dict(request.headers)
        self.retract = None
        self.body_sent = self.headers_received = self.traced = False
        if self.checkpoint is not None:
            # 回执写失败时抛 ImageSubmitNotSent，POST 不会发出。
            self.retract = await self.checkpoint(self.task_id, self.provider, self.model, soon_native=True,
                                                 **({'soon_reference_edit': True} if self.soon_reference_edit else {}))
            if not callable(self.retract):
                self.retract = None
        inner = request.extensions.get('trace')
        loop = asyncio.get_running_loop()
        watchdog = asyncio.timeout(None)
        # 断开和随后的取回共用同一个截止点；到取回时再按剩余时间重算，预留会被压缩到不够一次查询。
        self.deadline = candidate_deadline()
        # 有回执才能取回，所以只有这时才提前到候选截止前断开，把最后一次查询的时间留出来。
        cut = self.deadline if self.receipted else None
        stall = ''
        upload_stall = watchdog_seconds(UPLOAD_STALL_ENV, UPLOAD_STALL_SECONDS)
        # 只有可信传输会报 (written, handed, length)；没报过就不起上传看门狗，照旧由写超时和任务时限收尾。
        upload = None
        # 传输层重传时每次从 0 报起；只要有一次把整包交了出去，之后卡住也不能说没发出。
        handed_whole = False

        def arm(seconds, reason, *, capped=True):
            nonlocal stall
            when, stall = loop.time() + seconds, reason
            if capped and cut is not None and cut < when:
                when, stall = cut, 'task deadline'
            watchdog.reschedule(when)

        def idle():
            arm(watchdog_seconds(IDLE_ENV, IDLE_SECONDS), 'response body idle')

        def watch(written, handed, length):
            nonlocal upload, handed_whole
            upload = written, handed, length
            handed_whole |= length is None or handed >= length
            # 交出一块不算进展，写完一块（written 追上 handed）才重新计时。不提前到任务截止：
            # 上传阶段到了截止点仍由任务时限收尾，那时可能只是慢，不能按「写完后断开」去取回。
            if written == handed and not self.body_sent:
                arm(upload_stall, _UPLOAD_STALLED, capped=False)

        async def trace(name, info):
            self.traced = True
            if name.endswith('.send_request_body.complete'):
                self.body_sent = True
                # 从这一刻起上游已经收到整包，格子不能再显示「上传」。
                if self.progress_callback is not None:
                    self.progress_callback('provider_generating')
                arm(watchdog_seconds(FIRST_BYTE_ENV, FIRST_BYTE_SECONDS), 'no response headers')
            elif name.endswith('.receive_response_headers.complete'):
                self.headers_received = True
                idle()
            if inner is not None:
                await inner(name, info)

        request.extensions['trace'] = trace
        try:
            try:
                async with watchdog:
                    with image_upload_watch(watch):
                        response = await self.client.send(request, stream=True)
                    self.headers_received = True
                    await read_native_response(response, self.progress_callback if self.native_progress else None, idle=idle)
            except TimeoutError:
                if not watchdog.expired():
                    raise
                if stall != _UPLOAD_STALLED:
                    # 其余时限都在请求体写完或收到响应头后才起表，到这里请求一定已经送达。
                    raise SoonResponseStalled(stall, request=request) from None
                written, _handed, length = upload
                if not handed_whole:
                    # 交给传输层的字节上界不到 Content-Length，对端收不到完整请求，不会开始生成。
                    # 只提示可以重试，Agent 也不自动重发。
                    logger.warning('%s: request body stalled at %d/%d bytes; disconnected, client task %s withdrawn',
                                   _log_prefix(), written, length, self.task_id)
                    raise ImageSubmitNotSent(f'{_UPLOAD_STALLED} at {written}/{length} bytes', agent_replay_safe=False,
                                             message=upload_stalled_not_sent(upload_stall)) from None
                # 末块已交给传输层，只是没等到写完：发送缓冲区可能已把整包送达，按可能已提交保留回执。
                error = SoonResponseStalled(stall, request=request)
                error._image_submit_may_have_started = True
                raise error from None
        except ImageSubmitNotSent:
            await self.withdraw()
            raise
        except httpx.HTTPError as exc:
            if not self.may_have_reached(exc):
                await self.withdraw()
            raise
        if 400 <= response.status_code < 500:
            # 显式拒绝要撤号以免误判为可取回；但有受理迹象时不能仅凭 413/429 撤掉唯一回执或重发。
            if self.receipted and has_image_acceptance_evidence(_task_json(response)):
                raise _unknown('', self.task_id)
            await self.withdraw()
        return response

    def may_have_reached(self, exc):
        if self.body_sent or getattr(exc, '_image_submit_may_have_started', False):
            return True
        if self.traced:
            # httpcore 报告了进度却没写完请求体，上游收不到完整请求。
            return False
        # 没有 trace 的传输（测试桩、代理）无法证明请求体没送达，读侧错误按已送达处理。
        return not isinstance(exc, _UNSENT_ERRORS)

    def retrievable(self, *, response=None, error=None):
        if not self.receipted:
            return False
        if response is not None:
            return response.status_code >= 500
        return isinstance(error, httpx.HTTPError) and self.may_have_reached(error)

    async def recover(self, cause, progress_callback=None):
        logger.warning('%s: result unknown after %s at phase %s; retrieving client task %s',
                       _log_prefix(), cause, self.phase, self.task_id)
        deadline = self.deadline if self.deadline is not None else candidate_deadline()
        return await retrieve(self.provider, self.task_id, self.headers,
                              deadline=deadline, progress_callback=progress_callback)


def _log_prefix(origin=None):
    """标签与 apl 逐格日志同形（`[gen-task 号] candidate 格`），一次 grep 就能串起提交、断开和事后取回（#752）。"""
    scope = LOG_SCOPE.get()
    if scope:
        return f'[gen-task {scope[0]}] candidate {scope[1]}'
    if origin:
        history_id, index, *rest = origin
        if rest and rest[0]:
            return f'[gen-task {rest[0]}] candidate {index} (history {history_id})'
        return f'[history {history_id}] candidate {index}'
    return '[soon-native]'


async def soon_native_reopen(provider, task_id, headers, *, manual=False, deadline=None, origin=None):
    """服务重启后的续查与手动「重新取回」。返回形状与 `runware_nb3_reopen` 一致，但保留全部候选图。

    `deadline` 是回执里的墙钟时间；续查只查到这里，之后保留回执，等用户手动取回。
    `origin` 是 (历史记录号, 格序号[, 项目生图任务号])，只用于日志。
    """
    if manual:
        try:
            async with query_client(provider) as client:
                outcome, value = await query(client, task_id, headers)
        except (Exception, asyncio.CancelledError) as exc:
            # 只记异常类型：异常文本可能带服务商原话或地址，脱敏由上层的失败文案负责。
            # 取消也要记：Agent 槽位取回套着 10 s 超时，超时在这里表现为取消。
            logger.warning('%s: manual retrieval of client task %s raised %s',
                           _log_prefix(origin), task_id, type(exc).__name__)
            raise
        logger.warning('%s: manual retrieval of client task %s: %s', _log_prefix(origin), task_id, outcome)
        if outcome == 'failed':
            return outcome, {'error': failed_message(task_id, value), 'provider_confirmed_failure': True,
                             'charge_failure_code': CHARGE_UNCERTAIN}
        if outcome == 'refunded':
            return 'failed', {'error': refunded_message(task_id), 'provider_confirmed_failure': True}
        if outcome == 'expired':
            # 过期也是确定结论：结算掉这一格、不再保留回执；已扣费这一点由文案告诉用户。
            return 'failed', {'error': expired_message(task_id), 'provider_confirmed_failure': True,
                              'charge_failure_code': RESULT_EXPIRED}
        if outcome == 'refund_pending':
            # 不是终态，保留回执；带上文案，免得被说成「仍在生成」。
            return outcome, {'error': REFUND_PENDING_MESSAGE}
        return outcome, value if outcome == 'completed' else None
    logger.warning('%s: resuming retrieval of client task %s after a restart', _log_prefix(origin), task_id)
    loop = asyncio.get_running_loop()
    left = None if deadline is None else deadline - time.time()
    remaining = (generation.RESPONSES_POLL_MAX_SECONDS if left is None
                 else max(0.0, left - _query_reserve(left)))
    raw = await retrieve(provider, task_id, headers, deadline=loop.time() + remaining)
    return {**extract_images(raw)[0], 'recovered_via': RECOVERED_VIA}, raw
