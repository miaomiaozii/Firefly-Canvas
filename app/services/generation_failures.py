"""A11 policy and the typed boundary between image adapters and Agent tasks."""
from dataclasses import dataclass
from datetime import timezone
from email.utils import parsedate_to_datetime
import math
import re
import time
from contextlib import contextmanager
from contextvars import ContextVar

from fastapi import HTTPException
import httpx


AGENT_IMAGE_ATTEMPT = ContextVar('agent_image_attempt', default=False)
AGENT_IMAGE_ACCEPTED = ContextVar('agent_image_accepted', default=False)


def mark_accepted():
    if AGENT_IMAGE_ATTEMPT.get():
        AGENT_IMAGE_ACCEPTED.set(True)


@dataclass(frozen=True)
class Failure:
    code: str
    message: str
    hint: str
    retryable: bool = False
    aspect: bool = False

    def public(self):
        return {'code': self.code, 'message': self.message, 'hint': self.hint}


_UNKNOWN = Failure('UNKNOWN', '生成失败', '已标红；请检查生成记录后决定下一步。')
GATEWAY_TIMEOUT_MESSAGE = '服务商网关超时（约 2 分钟），上游可能已经生成并扣费。请先到服务商用量里核对，不要立即重试。'


def classify_generation_failure(error_text, http_status, provider, *, error_code=None):
    # Never infer a provider-specific policy from a provider name supplied by a caller.
    text = f'{error_code or ""} {error_text or ""}'.lower().replace('_', ' ')
    def matches(pattern):
        return re.search(pattern, text) is not None

    if (http_status == 402 or is_quota_429(http_status, error_code)
            or http_status == 403 and matches(r'quota|insufficient (?:balance|funds)|saldo|余额不足|额度|配额')):
        return Failure('QUOTA_EXHAUSTED', '服务商额度用尽', '已暂停剩余生成；请充值或更换服务商。')
    if http_status == 401:
        return Failure('INVALID_API_KEY', '服务商密钥无效', '已暂停剩余生成；请检查服务商密钥。')
    if http_status == 429:
        return Failure('RATE_LIMITED', '服务商限流', '请等待服务商的限流窗口结束。', True)
    if matches(r'无可用渠道|no (?:available |eligible )?channels?|model (?:not (?:found|exist)|does not exist|unavailable)|模型(?:不存在|不可用)'):
        return Failure('MODEL_UNAVAILABLE', '模型当前不可用', '只可切换到确认过的备选模型；或请用户在设置里换服务商。', True)
    if matches(r'content (?:policy|filter|reject)|moderation|safety (?:filter|reject|policy)|prompt (?:was )?blocked|安全审核|内容审核|敏感词'):
        return Failure('CONTENT_REJECTED', '服务商拒绝了提示词', '提示词未被改写；请用户检查服务商内容政策。')
    if matches(r'(?:ref(?:erence)? (?:image )?.{0,32}(?:upload|public url).{0,24}(?:fail|error)|upload.{0,20}(?:reference|ref image).{0,24}fail|参考图.{0,30}(?:上传失败|公网.{0,12}(?:失败|不可用))|ref upload failed)'):
        return Failure('REF_UPLOAD_FAILED', '参考图上传失败', '请检查参考图是否可访问。', True)
    aspect = matches(r'aspect[ -]ratio|宽高比|画幅|比例')
    if (aspect or matches(r'\bsize\b|尺寸|分辨率')) and matches(r'unsupported|not support|invalid|不支持|不合法|无效'):
        return Failure('INVALID_PARAMS', '服务商不支持生成参数', '请检查模型支持的比例或尺寸。', aspect, aspect)
    if http_status == 524:
        # #720: Cloudflare gives up on the origin after ~125 s, yet Soon still finishes and bills the task.
        return Failure('TRANSIENT', GATEWAY_TIMEOUT_MESSAGE, '请先到服务商用量里核对，不要立即重试。')
    if http_status == 408 or (http_status is not None and 500 <= http_status <= 599) or matches(
            r'connection (?:error|refused|reset|failed)|\btimeout\b|timed? out|超时|连接(?:错误|失败)'):
        return Failure('TRANSIENT', '服务商暂时无法完成请求', '稍后可按相同参数重试。', True)
    return _UNKNOWN


def is_quota_429(status, code):
    return status == 429 and code == 'insufficient_quota'


def retry_after_seconds(value, *, now=None):
    if value:
        try:
            seconds = float(value)
            if math.isfinite(seconds) and seconds >= 0:
                return seconds
        except (TypeError, ValueError):
            pass
        try:
            date = parsedate_to_datetime(value)
            if date.tzinfo is None:
                date = date.replace(tzinfo=timezone.utc)
            return max(0, date.timestamp() - (time.time() if now is None else now))
        except (TypeError, ValueError, OverflowError, OSError):
            pass
    return 30


class UpstreamImageFailure(HTTPException):
    def __init__(self, detail, *, status=None, code=None, retry_after=None, uncertain=False, sensitive=()):
        super().__init__(status_code=status or 502, detail=detail)
        self.upstream_status = status
        self.error_code = code
        self.retry_after = retry_after
        self.uncertain = uncertain
        self.sensitive = sensitive


class SoonH3SubmitRejected(UpstreamImageFailure):
    def __init__(self, detail, *, status, balance_rejection, sensitive=()):
        super().__init__(detail, status=status, sensitive=sensitive)
        self.balance_rejection = balance_rejection
        self.submission_unknown = False

    def failure_policy(self, detail):
        if self.balance_rejection or self.upstream_status == 402:
            return Failure('QUOTA_EXHAUSTED', '服务商额度用尽', '已暂停剩余生成；请充值或更换服务商。')
        if self.upstream_status in (401, 403):
            return Failure('INVALID_API_KEY', '服务商密钥无效', '已暂停剩余生成；请检查服务商密钥。')
        return Failure('INVALID_PARAMS', '服务商不支持生成参数', '请检查模型支持的比例或尺寸。')


class GeminiImageMissing(HTTPException):
    # The diagnostic includes model prose, not a provider task receipt or permission to replay.
    skip_text_task_id = True

    def __init__(self, message):
        super().__init__(status_code=502, detail=message)


class MultipartSizeFailure(HTTPException):
    def __init__(self, message):
        super().__init__(status_code=413, detail=message)
        self.submission_unknown = False


class ImageSubmitNotSent(HTTPException):
    def __init__(self, raw, *, agent_replay_safe, message=None):
        super().__init__(status_code=503, detail=message or '无法连接服务商（网络或 DNS 问题），请求没有发出，未扣费，可以直接重新生成。')
        self.raw = raw
        self.submission_unknown = False
        self.agent_replay_safe = agent_replay_safe


@contextmanager
def openai_image_submit_boundary(prompt, provider, *, prior_acceptance=False):
    try:
        yield
    except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
        # A final connect error does not erase a prior write in the existing transport retry budget.
        if prior_acceptance or getattr(exc, '_image_submit_may_have_started', False):
            raise
        raw = redact_failure_detail(str(exc), sensitive=(prompt, *sensitive_provider_values(provider)))
        raise ImageSubmitNotSent(raw, agent_replay_safe=not getattr(exc, '_image_transport_final', False)) from None


def has_image_acceptance_evidence(item):
    if isinstance(item, list):
        return any(has_image_acceptance_evidence(child) for child in item)
    if not isinstance(item, dict):
        return False
    if any(item.get(k) for k in ('id', 'task_id', 'taskId', 'request_id', 'requestId',
                                 'outputs', 'output', 'images', 'b64_json', 'url', 'accepted')):
        return True
    if any(str(item.get(k, '')).lower() in {'accepted', 'submitted', 'queued', 'pending',
                                           'running', 'processing', 'succeeded', 'completed'}
           for k in ('status', 'state')):
        return True
    return any(has_image_acceptance_evidence(child) for child in item.values() if isinstance(child, (dict, list)))


def response_failure(response, *, uncertain=False):
    try:
        body = response.json()
    except ValueError:
        body = None
    info = body.get('error', body) if isinstance(body, dict) else None
    code = (info.get('code') or info.get('type')) if isinstance(info, dict) else None
    status = response.status_code
    if 200 <= status < 300 and isinstance(info, dict):
        error_status = info.get('status') or info.get('status_code') or code
        if re.fullmatch(r'[45][0-9]{2}', str(error_status)):
            status = int(error_status)
    if isinstance(info, dict) and is_quota_429(status, info.get('type')):
        code = info['type']
    # Only explicit admission/validation rejection is safe; generic 5xx/408 may be post-acceptance.
    rejection = classify_generation_failure(response.text, status, None, error_code=code)
    explicit = rejection.code in {'RATE_LIMITED', 'MODEL_UNAVAILABLE', 'INVALID_PARAMS',
                                  'REF_UPLOAD_FAILED', 'CONTENT_REJECTED', 'QUOTA_EXHAUSTED', 'INVALID_API_KEY'}
    uncertain |= not (explicit and status >= 400 and status != 408)

    # Admission/output evidence wins even when a gateway labels the response as a rejection.
    uncertain |= has_image_acceptance_evidence(body)
    try:
        headers = response.request.headers
        sensitive = tuple(value for key, value in headers.items()
                          if re.search(r'authorization|secret|key|token|cookie|signature', key, re.I))
        sensitive += tuple(value.split(' ', 1)[-1] for value in sensitive)
    except (AttributeError, RuntimeError):
        sensitive = ()
    return UpstreamImageFailure(response.text, status=status, code=code, retry_after=response.headers.get('retry-after'),
                                uncertain=uncertain, sensitive=sensitive)


def provider_failure(exc):
    if isinstance(exc, UpstreamImageFailure):
        return exc
    if isinstance(exc, httpx.HTTPStatusError):
        return response_failure(exc.response, uncertain=exc.request.method != 'POST'
                                or bool(getattr(exc, 'upstream_task_id', '')))
    if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)):
        # Preserve pre-connection adapter failures, but never restart an SDK-finalized attempt.
        return UpstreamImageFailure('Connection error', code='timeout' if isinstance(exc, httpx.TimeoutException) else None,
                                    uncertain=bool(getattr(exc, '_image_transport_final', False)))
    if isinstance(exc, (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError)):
        # Once sending or waiting for a response, lack of ACK is not a rejection.
        return UpstreamImageFailure('Connection error or timeout', uncertain=True)
    return None


# Only the unlabelled token heuristic is ASCII; labelled secrets may use Unicode (#587).
_SECRET = re.compile(
    r'(?i)(?:https?://[^\s<>"\']+|(?:bearer|basic)\s+[^\s,;"\']+|'
    r'["\']?(?:[\w-]*(?:key|token|secret|password|authorization|credential|signature|cookie)[\w-]*)["\']?\s*[:=]\s*'
    r'(?:"[^"\r\n]*"|\'[^\'\r\n]*\'|[^\s,;}]*)|(?a:[\w+/=.-]{20,}))')
# 由客户端自己生成的 soon 任务号（#720，纯随机串）是用户拿去用量里对账的凭据，不是密钥；
# 只放过整串恰好是这个形状的，粘连了别的字符就照样抹掉。
_CLIENT_TASK_ID = re.compile(r'ff-[0-9a-f]{32}')


def _redact_match(match):
    text = match.group(0)
    return text if _CLIENT_TASK_ID.fullmatch(text) else '[redacted]'


def sensitive_provider_values(provider):
    from .providers import _AGENT_BATCH_QUOTA_AUTH

    pinned = _AGENT_BATCH_QUOTA_AUTH.get()
    if pinned and pinned[0] == (provider or {}).get('id'):
        yield pinned[1]

    def values(item):
        if isinstance(item, str):
            yield item
        elif isinstance(item, dict):
            for child in item.values():
                yield from values(child)
        elif isinstance(item, (list, tuple)):
            for child in item:
                yield from values(child)

    for key, item in (provider or {}).items():
        if re.search(r'key|token|secret|auth|header|credential|password|cookie', key, re.I):
            yield from values(item)
        elif isinstance(item, dict):
            yield from sensitive_provider_values(item)


def redact_failure_detail(value, *, sensitive=()):
    raw = str(value)
    for secret in sorted({s for s in sensitive if isinstance(s, str) and s}, key=len, reverse=True):
        raw = raw.replace(secret, '[redacted]')
    # 上游错误可能回显整个图层文件；保留前面的错误原因，不把 SVG 正文写进失败历史。
    raw = re.sub(r'<(?:[\w.-]+:)?svg\b.*', '[redacted]', raw[:16000], flags=re.I | re.S)
    return _SECRET.sub(_redact_match, raw)[:500]


def video_submit_failure(status, reason, *, sensitive=()):
    """Classify display only; callers retain their original acceptance and replay decision."""
    if status == 401:
        code, hint = 'INVALID_API_KEY', '请检查服务商密钥。'
    elif status == 402:
        code, hint = 'QUOTA_EXHAUSTED', '请检查服务商余额或额度。'
    elif status == 403 and re.search(r'\btos\b|terms\s+of\s+service|\bpolicy\b|服务条款|内容审核', reason, re.I):
        code, hint = 'CONTENT_REJECTED', '请联系服务商核对账号或渠道。'
    elif status in (400, 413, 415, 422):
        code, hint = 'INVALID_PARAMS', '请核对模型、时长、分辨率及参考素材是否符合服务商要求。'
    else:
        code, hint = 'UPSTREAM_REJECTED', '请联系服务商核对账号或渠道。'
    message = redact_failure_detail(reason, sensitive=sensitive) or f'服务商拒绝了视频提交（HTTP {status}）。'
    return Failure(code, message, hint).public()


def describe_failure(exc, provider, *, no_replay=False, sensitive=(), agent_batch=False):
    if isinstance(exc, ImageSubmitNotSent):
        if agent_batch:
            # Keep the existing Agent transient retry, but never restart a finalized SDK budget.
            retry = exc.agent_replay_safe and not no_replay
            return {'failure': Failure('TRANSIENT', exc.detail, '可由用户重新发起生成。').public(),
                    'details': {'raw': exc.raw}, 'replay_safe': retry, 'automatic_retry': retry,
                    'image_submit_not_sent': True}
        return {'failure': Failure('IMAGE_SUBMIT_NOT_SENT', exc.detail, '可由用户重新发起生成。').public(),
                'details': {'raw': exc.raw}, 'replay_safe': False, 'automatic_retry': False}
    if isinstance(exc, GeminiImageMissing):
        return {'failure': Failure('IMAGE_EMPTY_RESPONSE', exc.detail, '').public(),
                'replay_safe': False, 'automatic_retry': False}
    if charge_code := getattr(exc, 'charge_failure_code', None):
        # #720: 结果已扣费但过期（RESULT_EXPIRED），或失败了却没退回（CHARGE_UNCERTAIN）。
        # 重试可能再扣一次，所以不给重试建议，也不算「未产生结果」。
        return {'failure': Failure(charge_code, exc.detail, '').public(),
                'replay_safe': False, 'automatic_retry': False}
    if isinstance(exc, MultipartSizeFailure):
        return {'failure': Failure('REFERENCE_TOO_LARGE', exc.detail, '请换小一点的参考图。').public(),
                'replay_safe': False, 'automatic_retry': False}
    if isinstance(exc, SoonH3SubmitRejected):
        raw = redact_failure_detail(exc.detail, sensitive=(*sensitive, *exc.sensitive))
        result = exc.failure_policy(raw)
        return {'failure': result.public(), 'details': {'raw': raw}, 'replay_safe': False,
                'automatic_retry': False, 'pause_batch': result.code in {'INVALID_API_KEY', 'QUOTA_EXHAUSTED'}}
    upstream = provider_failure(exc)
    if upstream is None:
        return {'failure': _UNKNOWN.public(), 'replay_safe': False, 'automatic_retry': False}
    result = classify_generation_failure(upstream.detail, upstream.upstream_status, provider,
                                         error_code=upstream.error_code)
    raw = redact_failure_detail(upstream.detail, sensitive=(*sensitive, *upstream.sensitive))
    safe = not (no_replay or upstream.uncertain or result.code == 'UNKNOWN')
    fields = {'failure': result.public(), 'details': {'raw': raw}, 'replay_safe': safe,
              'automatic_retry': safe and result.retryable}
    if upstream.upstream_status in (401, 402) or is_quota_429(upstream.upstream_status, upstream.error_code):
        fields['pause_batch'] = True
    if result.code == 'RATE_LIMITED':
        fields['retry_after_seconds'] = retry_after_seconds(upstream.retry_after)
    if result.aspect:
        fields['adjust_aspect'] = True
    return fields
