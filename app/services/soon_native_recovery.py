"""#720：soon 原生 generateContent 被网关截断后，按客户端任务号取回结果。

soon 前面的 Cloudflare 约 125 s 收不到响应头就回 524，但上游照样生成、照样扣费，结果只在 soon 保留几小时。
所以提交时自己带上 `X-Studio-Task-Id`，回执先落盘；之后只发 GET 取回。重复 POST 会新建一次计费生成。
"""
from __future__ import annotations

import asyncio
import logging
import secrets
import time
from contextlib import asynccontextmanager

import httpx
from fastapi import HTTPException

from app.core import extract_images, strip_auth_scheme
from app.services import generation

from .generation_failures import ImageSubmitNotSent, redact_failure_detail
from .image_transport import shared_tls_context
from .project_history_settlement import image_candidate_timeout

logger = logging.getLogger(__name__)

ORIGIN = 'https://api.soonstudio.ai'
CLIENT_TASK_HEADER = 'X-Studio-Task-Id'
RECOVERED_VIA = 'soon_task'
# 用量记录比提交晚几秒才出现（V1 实测 8 s），连续这么久都查不到才算没有记录。
MISSING_GRACE_SECONDS = 60.0
POLL_INTERVAL_SECONDS = 10.0
# 留给最后一次查询和失败终态落盘的时间，避免候选超时先到，把可取回的结果说成「无法确认」。
FINAL_QUERY_RESERVE_SECONDS = 30.0
QUERY_TIMEOUT = httpx.Timeout(connect=10.0, read=20.0, write=10.0, pool=10.0)
# 状态连续认不出这么多次就停；停了仍可手动取回。
_UNRECOGNIZED_LIMIT = 3
# 这些错误发生时请求体还没写完，上游不可能开始生成。
_UNSENT_ERRORS = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, httpx.WriteError, httpx.WriteTimeout)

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


def is_soon_native_endpoint(url):
    try:
        target = httpx.URL(str(url or ''))
    except (httpx.InvalidURL, TypeError, ValueError):
        return False
    return target.scheme == 'https' and target.host == 'api.soonstudio.ai' and target.port is None


def new_client_task_id():
    # 任务号会出现在服务商用量里，只用随机串，不带项目、节点或用户信息；V2 实测 soon 接受这个 35 字符的形状。
    # 失败文案脱敏会把 ≥20 字符的连续串当密钥抹掉，这个形状在 generation_failures._CLIENT_TASK_ID 里放行。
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
    state = str((body or {}).get('status') or '').strip().upper()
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
    return when - FINAL_QUERY_RESERVE_SECONDS


class NativeSubmit:
    """一次 generateContent 调用的发送器：每次 POST 用新的客户端任务号，回执落盘后才发。

    413 降档重提也走这里，每次都换号，旧号随即被新回执覆盖。
    """

    def __init__(self, client, provider, model):
        self.client = client
        self.provider = provider
        self.model = model
        checkpoint = generation.IMAGE_POLL_RECEIPT.get()
        self.checkpoint = checkpoint if callable(checkpoint) else None
        self.task_id = ''
        self.headers = {}
        self.retract = None
        self.body_sent = False
        self.traced = False

    @property
    def receipted(self):
        return self.retract is not None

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
        self.body_sent = self.traced = False
        if self.checkpoint is not None:
            # 回执写失败时抛 ImageSubmitNotSent，POST 不会发出。
            self.retract = await self.checkpoint(self.task_id, self.provider, self.model, soon_native=True)
            if not callable(self.retract):
                self.retract = None
        inner = request.extensions.get('trace')

        async def trace(name, info):
            self.traced = True
            if name.endswith('.send_request_body.complete'):
                self.body_sent = True
            if inner is not None:
                await inner(name, info)

        request.extensions['trace'] = trace
        try:
            response = await self.client.send(request)
        except ImageSubmitNotSent:
            await self.withdraw()
            raise
        except httpx.HTTPError as exc:
            if not self.may_have_reached(exc):
                await self.withdraw()
            raise
        if 400 <= response.status_code < 500:
            # 显式拒绝不会生成；撤回任务号，免得被当成可取回的已受理任务。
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
        logger.warning('[soon-native] result unknown after %s; retrieving client task %s',
                       cause, self.task_id)
        return await retrieve(self.provider, self.task_id, self.headers,
                              deadline=candidate_deadline(), progress_callback=progress_callback)


async def soon_native_reopen(provider, task_id, headers, *, manual=False, deadline=None):
    """服务重启后的续查与手动「重新取回」。返回形状与 `runware_nb3_reopen` 一致，但保留全部候选图。

    `deadline` 是回执里的墙钟时间；续查只查到这里，之后保留回执，等用户手动取回。
    """
    if manual:
        async with query_client(provider) as client:
            outcome, value = await query(client, task_id, headers)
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
    loop = asyncio.get_running_loop()
    remaining = (generation.RESPONSES_POLL_MAX_SECONDS if deadline is None
                 else max(0.0, deadline - time.time() - FINAL_QUERY_RESERVE_SECONDS))
    raw = await retrieve(provider, task_id, headers, deadline=loop.time() + remaining)
    return {**extract_images(raw)[0], 'recovered_via': RECOVERED_VIA}, raw
