"""Provider and result failure boundary for paid project local edits (#545)."""
from contextlib import contextmanager
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from fastapi import HTTPException
import httpx
from PIL import Image, UnidentifiedImageError
from requests import exceptions as requests_errors

from firefly_generation import ModelRoutingError
from firefly_projects import ProjectStoreError
from .agent_ops_async import run_blocking_to_completion
from .generation_failures import (
    AGENT_IMAGE_ACCEPTED,
    AGENT_IMAGE_ATTEMPT,
    classify_generation_failure,
    provider_failure,
)
from .image_transport import _IMAGE_UPLOAD_RETRY_BUDGET


class LocalEditProviderError(Exception):
    def __init__(self, code: str, status: int, message: str, submission_unknown: bool = False):
        super().__init__(message)
        self.code = code
        self.status = status
        self.message = message
        self.submission_unknown = submission_unknown


_FAILURES = {
    'AUTH_FAILED': ('local_edit_auth', 401, '局部编辑鉴权失败，请检查服务商凭据和权限。'),
    'CONTENT_REJECTED': ('local_edit_content_rejected', 422, '局部编辑未通过服务商的内容审核。'),
    'INVALID_PARAMS': ('local_edit_invalid_params', 400, '服务商不支持本次局部编辑的参数，请检查模型、图片和尺寸。'),
    'RATE_LIMITED': ('local_edit_rate_limited', 429, '局部编辑被服务商限流，请稍后再试。'),
    'QUOTA_EXHAUSTED': ('local_edit_quota', 402, '服务商余额或额度不足，无法完成局部编辑。'),
    'NETWORK_ERROR': ('local_edit_network', 502, '局部编辑网络连接或结果下载失败。'),
    'DAMAGED_IMAGE': ('local_edit_invalid_image', 502, '在线局部编辑没有返回可读取的有效图片。'),
    'SUBMISSION_UNKNOWN': ('local_edit_submission_unknown', 502, '局部编辑结果无法确认。'),
}


def local_edit_error(kind: str, *, submission_unknown: bool = False) -> LocalEditProviderError:
    code, status, message = _FAILURES[kind]
    submission_unknown |= kind == 'SUBMISSION_UNKNOWN'
    if submission_unknown:
        message += '可能已扣费，请先核对服务商任务与用量。'
    return LocalEditProviderError(code, status, message, submission_unknown)


def local_edit_failure(error: Exception) -> LocalEditProviderError:
    """Project an exception to a stable public error, never including upstream details."""
    chain = []
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        chain.append(error)
        error = error.__cause__

    accepted = AGENT_IMAGE_ACCEPTED.get() or any(getattr(cause, 'upstream_task_id', None) for cause in chain)
    for cause in chain:
        if isinstance(cause, LocalEditProviderError):
            return cause
        if isinstance(cause, ModelRoutingError):
            return local_edit_error('INVALID_PARAMS')
        if isinstance(cause, (UnidentifiedImageError, Image.DecompressionBombError)):
            return local_edit_error('DAMAGED_IMAGE')
        if isinstance(cause, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, requests_errors.ConnectTimeout)):
            return local_edit_error('NETWORK_ERROR', submission_unknown=accepted)
        if isinstance(cause, (httpx.TransportError, requests_errors.ConnectionError, requests_errors.Timeout,
                              requests_errors.ChunkedEncodingError, TimeoutError, ConnectionError)):
            return local_edit_error('NETWORK_ERROR', submission_unknown=True)

    for cause in chain:
        upstream = provider_failure(cause)
        if upstream is None and not isinstance(cause, (HTTPException, ProjectStoreError)):
            continue
        status = upstream.upstream_status if upstream is not None else getattr(cause, 'status_code', None)
        detail = str(getattr(upstream or cause, 'detail', cause))[:16000]
        code = upstream.error_code if upstream is not None else None
        shared_code = classify_generation_failure(detail, status, None, error_code=code).code
        normalized = re.sub(r'([a-z])([A-Z])', r'\1 \2', f'{code or ""} {detail}').lower().replace('_', ' ')
        # On explicit rejections, shared uncertainty can still carry evidence of provider admission.
        explicit_rejection = status is not None and status >= 400 and status != 408 and shared_code in {
            'RATE_LIMITED', 'MODEL_UNAVAILABLE', 'INVALID_PARAMS', 'REF_UPLOAD_FAILED', 'CONTENT_REJECTED', 'QUOTA_EXHAUSTED',
        }
        uncertain = accepted or bool(explicit_rejection and upstream and upstream.uncertain)
        if status == 401:
            return local_edit_error('AUTH_FAILED', submission_unknown=uncertain)
        if status == 402 or shared_code == 'QUOTA_EXHAUSTED' or re.search(
                r'quota (?:exceeded|exhausted)|(?:insufficient|out of) (?:quota|balance|credit|funds)|余额不足|额度不足', normalized):
            return local_edit_error('QUOTA_EXHAUSTED', submission_unknown=uncertain)
        if status == 429 or re.search(r'rate limit|too many requests|\bthrottl\w*\b|限流', normalized):
            return local_edit_error('RATE_LIMITED', submission_unknown=uncertain)
        if shared_code == 'CONTENT_REJECTED' or re.search(
                r'data inspection failed|content (?:policy|filter|reject)|(?:input|output) safety (?:risk|violation)', normalized):
            return local_edit_error('CONTENT_REJECTED', submission_unknown=uncertain)
        if status == 403 or re.search(
                r'unauthenticated|unauthorized|invalid (?:api )?key|authentication (?:failed|error)|鉴权失败|未配置[^\n]{0,120}api[ -]?key', normalized):
            return local_edit_error('AUTH_FAILED', submission_unknown=uncertain)
        if status in {400, 413, 415, 422} or shared_code in {'INVALID_PARAMS', 'MODEL_UNAVAILABLE', 'REF_UPLOAD_FAILED'} or re.search(
                r'invalid (?:request|argument|param)|bad request|参数错误', normalized):
            return local_edit_error('INVALID_PARAMS', submission_unknown=uncertain)
        if isinstance(cause, ProjectStoreError) and re.search(r'不是有效图片|不支持的图片格式', normalized):
            return local_edit_error('DAMAGED_IMAGE')
        if status in {408, 504} or re.search(r'connection (?:error|reset|refused)|\btimeout\b|timed out|超时', normalized):
            return local_edit_error('NETWORK_ERROR', submission_unknown=True)
    return local_edit_error('SUBMISSION_UNKNOWN')


@contextmanager
def local_edit_attempt():
    # Use the shared typed attempt without inheriting upload retries from the generation caller.
    attempt_token = AGENT_IMAGE_ATTEMPT.set(True)
    accepted_token = AGENT_IMAGE_ACCEPTED.set(False)
    retry_token = _IMAGE_UPLOAD_RETRY_BUDGET.set({'remaining': 0})
    try:
        yield
    except LocalEditProviderError:
        raise
    except Exception as error:
        raise local_edit_failure(error) from None
    finally:
        _IMAGE_UPLOAD_RETRY_BUDGET.reset(retry_token)
        AGENT_IMAGE_ACCEPTED.reset(accepted_token)
        AGENT_IMAGE_ATTEMPT.reset(attempt_token)


async def download_local_edit_result(url: str) -> bytes:
    from . import generation

    timeout = httpx.Timeout(connect=20.0, read=300.0, write=60.0, pool=20.0)
    with TemporaryDirectory(prefix='firefly-local-edit-') as directory:
        path = Path(directory) / 'model-result'
        try:
            await generation._download_generation_asset(url, path, timeout)
        except ProjectStoreError as error:
            # DNS resolution failures are chained; safety and representation rejections are not.
            code = 'NETWORK_ERROR' if isinstance(error.__cause__, (OSError, TimeoutError)) else 'DAMAGED_IMAGE'
            raise local_edit_error(code) from None
        except (httpx.TransportError, httpx.HTTPStatusError, TimeoutError):
            raise local_edit_error('NETWORK_ERROR') from None
        except (httpx.DecodingError, httpx.InvalidURL, OSError, ValueError):
            raise local_edit_error('DAMAGED_IMAGE') from None
        # #735：校验要解码整张图，读取要读整个文件，都放到线程里。退出 with 时会删掉这个目录，
        # 取消时要等线程放开文件再退出，Windows 删不掉打开着的文件。
        try:
            await run_blocking_to_completion(generation.validate_generated_image, path)
            return await run_blocking_to_completion(path.read_bytes)
        except (ProjectStoreError, OSError):
            raise local_edit_error('DAMAGED_IMAGE') from None
