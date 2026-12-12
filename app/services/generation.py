# generation domain — extracted from app/services.py (W1d)
import math
import sys
import time
from contextlib import ExitStack
import threading  # noqa: E402
import random  # noqa: E402
import email.utils  # noqa: E402
from fractions import Fraction  # noqa: E402
from ._base import *  # noqa: F401,F403
import app.services as _svc  # noqa: E402
from app.core import _local_upload_kind_ext, banana_model_family, bounded_seedream_size, clamp_size_to_spec, looks_like_gemini_image_model, model_spec_for  # noqa: E402,F401
from .comfyui_workflows import COMFYUI_MAX_REFERENCES, COMFYUI_REFERENCE_JPEG_QUALITY, comfyui_edit_target_size, comfyui_h3_resolution, comfyui_h3_workflow, comfyui_pe_enabled, comfyui_ratio_is_auto, comfyui_resolution_tier  # noqa: E402
from app.media_types import (MEDIA_EXTENSIONS as _MEDIA_EXTENSIONS, MEDIA_PROBE_BYTES as _MEDIA_PROBE_BYTES,
                             sniff_media_type as _sniff_media_type, validated_image_format_metadata)
from firefly_diagnostics import emit as _diag_emit
from firefly_generation import (GEMINI_NATIVE_NB3_MODEL, SOON_RUNWARE_NB3_MODEL, is_comfly_image_provider, is_gemini_nb3_native_route, is_soon_openrouter_video_model, is_soon_provider,
                                is_soon_native_layer_split_route, match_bounded_image_model_spec, match_seedream_image_spec,
                                soon_gemini_native_model, soon_image_size_alignment, soon_matting_mode)
from .generation_failures import (AGENT_IMAGE_ATTEMPT, GeminiImageMissing, UpstreamImageFailure, classify_generation_failure,
                                  has_image_acceptance_evidence, mark_accepted, openai_image_submit_boundary,
                                  provider_failure, redact_failure_detail, response_failure,
                                  retry_after_seconds, sensitive_provider_values, video_submit_failure)
from .media import generation_reference_to_data_url as _generation_reference_to_data_url, generation_reference_bytes as _generation_reference_bytes, _generation_reference_value, is_explicit_image_mask
from .agent_ops_async import run_blocking_to_completion
from .agent_video_wire import (
    AGENT_VIDEO_SUBMIT_URL, AgentVideoPlan, SOON_VIDEO_CHANNEL, SOON_VIDEO_CHANNEL_HEADER,
    _open_agent_video_receipt, _prepare_agent_video_execution,
    soon_video_status_url, soon_video_submit_url,
)
from .model_specs import load_specs
from .providers import _AGENT_BATCH_QUOTA_AUTH, _soon_reference_edit_provider, _soon_url_auto_provider, load_upstream_direct
from .upstream_http import create_upstream_async_client as _create_upstream_async_client, create_upstream_client as _create_upstream_client
from .image_transport import create_image_transport_client as _create_image_transport_client, image_response_json as _image_response_json, record_image_decode as _record_image_decode, _record_current_image_decode, _image_upload_retry_scope, image_upload_progress as _image_upload_progress
from .multipart_edit_budget import MultipartReference, multipart_edit_budget, multipart_edit_budget_scope
from .image_request_budget import (AnimatedReference, PreparedReference as _BudgetPreparedReference,
                                   lookup_known_body_limit as _lookup_known_body_limit,
                                   lookup_known_edit_file_limit as _lookup_known_edit_file_limit,
                                   prepare_budgeted_request as _prepare_budgeted_request, reference_projection as _reference_projection,
                                   temporary_413_target as _temporary_413_target)

# #493：每候选发送副本报告（ContextVar 任务本地）：路由快照后写入历史与节点标注；原图永不动，重试重算直接覆盖。
_REFERENCE_PREPARATION = ContextVar('reference_preparation', default=None)
from app.services.video_batch_receipts import VIDEO_BATCH_RECEIPT_REQUIRED

IMAGE_POLL_RECEIPT = ContextVar('image_poll_receipt', default=None)
# #704 / ADR 0006：这些接口没有蒙版字段，发出去会被当成普通参考图或被丢弃，只能明确拒绝。
MASK_NEEDS_RUNWARE = '当前接口不支持蒙版重绘，请求未发出；请改用 soon 的 Runware 通道（Nano Banana 3）或局部编辑的「模型重绘（蒙版）」模式。'


def clear_reference_preparation():
    _REFERENCE_PREPARATION.set(None)


def open_reference_preparation():
    # asyncio.gather 子任务继承的是 context 的浅拷贝：子任务里 .set() 新值传不回父任务。
    # 父任务先放一个可变 box，子任务往里写，跨 gather 也能拿到报告。
    box = {'__box__': True, 'report': None}
    _REFERENCE_PREPARATION.set(box)
    return box


def record_reference_preparation(report):
    holder = _REFERENCE_PREPARATION.get()
    if isinstance(holder, dict) and holder.get('__box__'):
        holder['report'] = report
    else:
        _REFERENCE_PREPARATION.set(report)


def snapshot_reference_preparation():
    report = _REFERENCE_PREPARATION.get()
    if isinstance(report, dict) and report.get('__box__'):
        report = report.get('report')
    return copy.deepcopy(report) if report else None


def _seedream_reference_pixel_limit(model):
    match = match_seedream_image_spec(model, load_specs().get('image_models', {}))
    limit = match[1].get('limits', {}).get('max_reference_pixels') if match else None
    return limit if type(limit) is int and limit > 0 else None


def _budgeted_prepared_references(references, *, max_pixels=None):
    prepared = []
    for index, ref in enumerate(references):
        raw_source = _generation_reference_value(ref)
        # 大小写不敏感的远程判定（HTTPS:// 也是远程）；先于本地解析，避免大写 scheme 被误当本地图报 400。
        # 远程串诚实计入请求体、永不压（不抓取、不改写，阶梯上不推进）。
        if raw_source.lower().startswith(('http://', 'https://')):
            prepared.append(_BudgetPreparedReference(index, passthrough_value=raw_source))
            continue
        value = _generation_reference_to_data_url(ref, max_edge=10 ** 9)  # #500：基线=原图字节，不再强制 4096 预缩放；超限由序列化级阶梯处理
        if value.startswith(('http://', 'https://')):
            prepared.append(_BudgetPreparedReference(index, passthrough_value=value))
            continue
        _header, _encoded = value.split(';base64,', 1)
        raw = base64.b64decode(_encoded, validate=True)
        mime = _header[5:].split(';', 1)[0]
        try:
            prepared.append(_BudgetPreparedReference(index, raw=raw, mime_hint=mime, max_pixels=max_pixels))
        except AnimatedReference:
            # 只允许已确认未超像素预算的动图原样发送。
            prepared.append(_BudgetPreparedReference(index, passthrough_value=value))
        except (OSError, ValueError) as exc:
            if max_pixels is not None:
                raise HTTPException(status_code=400, detail={
                    'code': 'image_generation_reference_invalid',
                    'message': '参考图无法按尺寸上限准备，请检查原图。',
                }) from exc
            if not isinstance(exc, ValueError):
                raise
            prepared.append(_BudgetPreparedReference(index, passthrough_value=value))
    return prepared


async def _prepare_json_image_references(model, references):
    limit = _seedream_reference_pixel_limit(model) if references else None
    if limit is not None:
        return await run_blocking_to_completion(_budgeted_prepared_references, references, max_pixels=limit)
    return _budgeted_prepared_references(references)


def _reference_report(prepared, body_bytes, *, policy, resubmits=0, rejected_bodies=()):
    return {'policy': policy, 'changed': any(r.changed for r in prepared), 'body_bytes': int(body_bytes),
            'resubmits': int(resubmits), 'rejected_body_bytes': [int(b) for b in rejected_bodies],
            'references': [_reference_projection(r) for r in prepared]}


async def _budgeted_json_send(client, build_request, prepared_refs, known_limit, *, send_request=None,
                              allow_resubmit=True):
    """#493：只压发送副本，按实际序列化字节数从最大者开始 first-fit。
    允许重发时，413 已知上限最多重提一次，未知上限用 floor(被拒正文×0.85) 最多重提四次且不写回。
    #721 的一次授权不能因 413 变成多次提交。
    """
    send = client.send if send_request is None else send_request
    holder = _REFERENCE_PREPARATION.get()
    if isinstance(holder, dict) and holder.get('__box__'):
        holder['report'] = None  # 同一 box 可跨多次发送，报告必须对应最后一次。
    else:
        clear_reference_preparation()
    if known_limit is not None:
        outcome = _prepare_budgeted_request(prepared_refs, build_request=build_request, local_bytes=known_limit.local_bytes)
        request = outcome.request
        response = await send(request)
        if response.status_code == 413:
            movers = [r for r in prepared_refs if r.has_next_stage()]
            rejected = [len(request.content)]
            if allow_resubmit and movers:
                max(movers, key=lambda r: (r.current_bytes, -r.index)).advance()
                request = build_request(prepared_refs)
                response = await send(request)
                record_reference_preparation(_reference_report(prepared_refs, len(request.content), policy='known_cap', resubmits=1, rejected_bodies=rejected))
            else:
                record_reference_preparation(_reference_report(prepared_refs, len(request.content), policy='known_cap', rejected_bodies=rejected))
        elif outcome.changed or any(ref.pixel_limited for ref in prepared_refs):
            record_reference_preparation(_reference_report(prepared_refs, len(request.content), policy='known_cap'))
        return response, request
    request = build_request(prepared_refs)
    response = await send(request)
    rejected_bodies, resubmits = [], 0
    while allow_resubmit and response.status_code == 413 and resubmits < 4 and any(r.has_next_stage() for r in prepared_refs):
        rejected_bodies.append(len(request.content))
        target = _temporary_413_target(len(request.content))
        try:
            outcome = _prepare_budgeted_request(prepared_refs, build_request=build_request, local_bytes=target - 1)
        except HTTPException as exc:
            # 临时目标不是供应商硬限制；只要还有更小的副本，就交由供应商裁决。
            best = build_request(prepared_refs)
            if not (isinstance(exc.detail, dict) and exc.detail.get('code') == 'request_body_floor_exceeded') \
                    or len(best.content) >= len(request.content):
                if isinstance(exc.detail, dict):
                    exc.detail['rejected_body_bytes'] = list(rejected_bodies)
                raise
            request = best
            response = await send(request)
            resubmits += 1
            break
        request = outcome.request
        response = await send(request)
        resubmits += 1
    if rejected_bodies or any(ref.pixel_limited for ref in prepared_refs):
        policy = 'unknown_cap_413' if rejected_bodies else 'reference_pixels'
        record_reference_preparation(_reference_report(prepared_refs, len(request.content), policy=policy, resubmits=resubmits, rejected_bodies=rejected_bodies))
    return response, request
import logging
logger = logging.getLogger(__name__)

def image_query_outcome(payload, *, fal=False):
    """Classify an observation before treating any attached data as a result."""
    if not isinstance(payload, dict):
        return 'unknown', ''
    if fal:
        status = str(payload.get('status') or '').strip().upper()
    else:
        # #543: The inner task state outranks envelope metadata; an outer-only state
        # still gates images when the nested object is just a result container.
        status = image_task_status(payload).strip() or str(
            payload.get('status') or payload.get('task_status') or '').strip().upper()
    success = {'COMPLETED', 'SUCCEEDED', 'SUCCESS'} if fal else IMAGE_TASK_SUCCESS_STATUSES
    failed = {'ERRORED', 'ERROR', 'FAILED', 'CANCELLED'} if fal else IMAGE_TASK_FAILED_STATUSES
    if status in failed:
        return 'failed', status
    if status in success:
        return 'completed', status
    if status in {'PENDING', 'QUEUED', 'IN_QUEUE', 'IN_PROGRESS', 'RUNNING', 'PROCESSING',
                  'SUBMITTED', 'GENERATING', 'STARTED', 'EXECUTING'}:
        return 'running', status
    if not fal and not status:
        # Some shared endpoints use an image-only result envelope with no status field.
        try:
            if extract_image(payload):
                return 'completed', status
        except HTTPException:
            pass
    return 'unknown', status


async def wait_for_image_task(client, task_id, provider=None, model='', *, headers=None):
    is_apimart = is_apimart_provider(provider)
    timeout = APIMART_IMAGE_TASK_TIMEOUT if is_apimart else IMAGE_TASK_TIMEOUT
    interval = APIMART_IMAGE_POLL_INTERVAL if is_apimart else IMAGE_POLL_INTERVAL
    initial_delay = APIMART_IMAGE_INITIAL_POLL_DELAY if is_apimart else 0
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    budget = asyncio.timeout_at(deadline)
    last_retry_status = None
    unknown_streak = 0
    request_options = {'single_attempt': True}
    if model:
        request_options['model'] = model
    if headers is not None:
        # The account was checked against the receipt; later settings changes cannot redirect this poll.
        request_options['headers'] = headers
    # #543: Only the poll loop retries a GET, so delays and in-flight reads share one deadline.
    try:
        async with budget:
            if initial_delay:
                await asyncio.sleep(min(initial_delay, max(0.0, deadline - loop.time())))
            while loop.time() < deadline:
                delay = interval
                try:
                    payload = await _svc._main('fetch_image_task_payload')(
                        client, task_id, provider, **request_options)
                except httpx.HTTPStatusError as exc:
                    if loop.time() >= deadline:
                        break
                    code = exc.response.status_code
                    if not (500 <= code < 600 or code in (408, 425, 429)):
                        exc.upstream_status = code
                        raise
                    last_retry_status = code
                    try:
                        retry_after = _retry_after_seconds(exc.response)
                    except OSError:
                        # Some dates are outside the platform's local timestamp range.
                        retry_after = None
                    if retry_after is not None:
                        delay = max(interval, min(30.0, retry_after))
                except (httpx.TimeoutException, httpx.NetworkError, httpx.ProxyError, httpx.RemoteProtocolError,
                        httpx.DecodingError, json.JSONDecodeError, UnicodeDecodeError):
                    pass
                else:
                    if loop.time() >= deadline:
                        break
                    outcome, status = image_query_outcome(payload)
                    if outcome == 'completed':
                        return payload
                    if outcome == 'failed':
                        reason = image_task_fail_reason(payload)
                        if AGENT_IMAGE_ATTEMPT.get():
                            raise UpstreamImageFailure(reason, uncertain=True)
                        error = HTTPException(status_code=502, detail=f'生图任务失败：{reason}')
                        error.provider_confirmed_failure = True
                        raise error
                    # #235: Count consecutive task observations; a transient GET supplies none.
                    unknown_streak = unknown_streak + 1 if status in IMAGE_TASK_UNKNOWN_STATUSES else 0
                    if unknown_streak >= IMAGE_TASK_UNKNOWN_TERMINAL_AFTER:
                        raise HTTPException(status_code=502, detail=f'生图任务不存在或状态未知（task_id={task_id}，连续 {unknown_streak} 次查询返回 {status}），请确认任务 ID 后显式重试')
                await asyncio.sleep(min(delay, max(0.0, deadline - loop.time())))
    except Exception as exc:
        if not isinstance(exc, TimeoutError) or not budget.expired():
            exc.upstream_task_id = task_id
            raise
    error = HTTPException(status_code=504, detail=f'生图任务超时（已等待 {int(timeout)} 秒），结果未知，task_id={task_id}')
    error.upstream_task_id = task_id
    error.upstream_status = last_retry_status
    error.submission_unknown = True
    raise error

def smart_owned_result_items(images: List[Any], paths: List[str]) -> List[Any]:
    """Return generated results, including legacy results without the marker."""
    return [item for item in images if isinstance(item, dict) and item.get('loopInputPreview') is not True and (item.get('generatedResult') is True or any((_svc._main('json_references_media_path')(item, path) for path in paths)))]

def generate_video_preview_image(path: str, width: int, time_seconds: float = 0.5) -> Image.Image:
    ffmpeg = shutil.which('ffmpeg')
    if not ffmpeg:
        raise RuntimeError('未找到 ffmpeg，无法生成视频预览图')
    seek = max(0.0, float(time_seconds))
    deadline = time.monotonic() + 60
    for position in (seek, 0.0) if seek else (0.0,):
        # PNG avoids ffmpeg 9's JPEG range restriction for RGB video (#526).
        cmd = [ffmpeg, '-hide_banner', '-loglevel', 'error', '-ss', str(position), '-i', path,
               '-frames:v', '1', '-vf', f"scale='min({width},iw)':-2", '-c:v', 'png', '-f', 'image2pipe', 'pipe:1']
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired(cmd, 60)
        proc = subprocess.run(cmd, capture_output=True, timeout=remaining)
        if proc.returncode:
            reason = proc.stderr.decode('utf-8', errors='replace').strip()
            raise RuntimeError(f'ffmpeg 抽帧失败：{reason[:300]}' if reason else 'ffmpeg 抽帧失败')
        if proc.stdout:
            with Image.open(BytesIO(proc.stdout)) as frame:
                img = ImageOps.exif_transpose(frame)
                img.thumbnail((width, width), Image.LANCZOS)
                return img.convert('RGB')
        # A successful seek past EOF can produce no frame. Only that case retries.
    raise RuntimeError('ffmpeg 未能抽取视频首帧')

async def classify_image_with_provider(abs_path, provider_id='', model='', ms_model='', prompt=''):
    text, resolved_model = await _svc._main('caption_image_with_provider')(abs_path, _svc.asset_classification_prompt(prompt), provider_id or _svc._main('get_primary_provider_id')(), model, ms_model)
    classification = _svc.parse_asset_classification_text(text)
    classification['model'] = resolved_model
    classification['provider'] = provider_id or _svc._main('get_primary_provider_id')()
    return classification

async def upload_media_for_apimart(client, provider, ref_url: str, kind: str) -> str:
    """按 kind 分派到对应的 APIMart 上传器，拿回上游可用的 http/https/asset:// URL。"""
    if kind == 'video':
        return await _svc._main('upload_video_for_apimart')(client, provider, ref_url)
    if kind == 'audio':
        return await _svc._main('upload_audio_for_apimart')(client, provider, ref_url)
    return await _svc._main('upload_image_for_apimart')(client, provider, ref_url)

async def submit_volcengine_avatar_asset(public_url: str, name: str, kind: str, project_name: str='default', group_name: str='') -> str:
    """把公网可访问素材提交到火山 Ark 私域素材库（异步）。返回 Asset Id 作为任务 ID。"""
    async with _create_upstream_async_client(f"https://{_svc.VOLCENGINE_ARK_ASSET_HOST}", direct=load_upstream_direct(), timeout=120) as client:
        group_id = await _svc.volcengine_ensure_asset_group(client, project_name, group_name)
        created = await _svc.volcengine_ark_asset_call(client, 'CreateAsset', {'GroupId': group_id, 'URL': public_url, 'AssetType': apimart_avatar_asset_type(kind), 'Name': (name or 'asset')[:60], 'ProjectName': (project_name or 'default').strip() or 'default'})
    asset_id = str(created.get('Id') or '').strip()
    if not asset_id:
        raise HTTPException(status_code=502, detail=f'火山 CreateAsset 未返回 Asset Id：{str(created)[:200]}')
    return asset_id

async def check_volcengine_avatar_task(asset_id: str, project_name: str='default') -> Dict[str, Any]:
    """查询一次火山素材状态。返回 {status: Active/Processing/Failed, asset_uri, detail}。"""
    async with _create_upstream_async_client(f"https://{_svc.VOLCENGINE_ARK_ASSET_HOST}", direct=load_upstream_direct(), timeout=60) as client:
        info = await _svc.volcengine_ark_asset_call(client, 'GetAsset', {'Id': asset_id, 'ProjectName': (project_name or 'default').strip() or 'default'})
    status = str(info.get('Status') or '').strip()
    if status == 'Active':
        return {'status': 'Active', 'asset_uri': f'asset://{asset_id}', 'detail': ''}
    if status == 'Failed':
        return {'status': 'Failed', 'asset_uri': '', 'detail': '火山素材处理失败，无法用于推理。'}
    return {'status': 'Processing', 'asset_uri': '', 'detail': '火山素材处理中'}

async def upload_local_video_to_cloud(ref_url: str, service: str='auto') -> Dict[str, str]:
    ref_url = str(ref_url or '').strip()
    if ref_url.startswith('http://') or ref_url.startswith('https://'):
        return {'url': ref_url, 'source': ref_url, 'service': 'existing'}
    path = _svc._main('local_media_path_for_cloud_upload')(ref_url)
    service = str(service or os.getenv('CLOUD_VIDEO_UPLOAD_SERVICE', 'auto') or 'auto').strip().lower()
    if service in {'litterbox', 'catbox'}:
        return await upload_video_to_litterbox(path, ref_url)
    if service in {'temp', 'temp.sh', 'tempsh'}:
        return await upload_video_to_temp_sh(path, ref_url)
    errors = []
    for name, func in (('litterbox', upload_video_to_litterbox), ('temp.sh', upload_video_to_temp_sh)):
        try:
            return await func(path, ref_url)
        except HTTPException as exc:
            errors.append(f'{name}: {exc.detail}')
    raise HTTPException(status_code=502, detail='云端上传失败：' + '；'.join(errors))

async def upload_local_video_to_temp_sh(ref_url: str) -> Dict[str, str]:
    return await upload_local_video_to_cloud(ref_url, 'auto')

async def generate_modelscope_provider_image(prompt, size, model, reference_images=None, provider=None):
    clean_token = _svc.modelscope_api_key()
    if not clean_token:
        raise HTTPException(status_code=400, detail='未配置 ModelScope API Key，请在 API 设置中填写。')
    width, height = parse_size_pair(size)
    refs = []
    for ref in (reference_images or [])[:ONLINE_IMAGE_REFERENCE_MAX]:
        if not ref.get('url'):
            continue
        refs.append(_svc.modelscope_image_url(ref.get('url', ''), max_size=1536))
    headers = {'Authorization': f'Bearer {clean_token}', 'Content-Type': 'application/json', 'X-ModelScope-Async-Mode': 'true'}
    payload = {'model': selected_model(model, MODELSCOPE_DEFAULT_IMAGE_MODEL), 'prompt': prompt.strip()}
    if width and height:
        payload['width'] = width
        payload['height'] = height
        payload['size'] = f'{width}x{height}'
    if refs:
        payload['image_url'] = refs
    api_root = modelscope_image_api_root()
    from app.services.image_transport import shared_tls_context
    async with _create_image_transport_client(provider, client_factory=httpx.AsyncClient, phase_tag='generate', max_upload_retries=2, timeout=AI_REQUEST_TIMEOUT, target_url=api_root, direct=load_upstream_direct(), verify=await shared_tls_context()) as client:
        submit_res = await client.post(f'{api_root}/images/generations', headers=headers, json=payload)
        submit_res.raise_for_status()
        raw = submit_res.json()
        task_id = raw.get('task_id')
        if not task_id:
            try:
                return (extract_image(raw), raw)
            except HTTPException:
                raise HTTPException(status_code=502, detail=f'ModelScope 未返回 task_id：{raw}')
        mark_accepted()
        deadline = time.monotonic() + AI_REQUEST_TIMEOUT
        last_payload = raw
        while time.monotonic() < deadline:
            await asyncio.sleep(IMAGE_POLL_INTERVAL)
            try:
                result = await client.get(f'{api_root}/tasks/{task_id}', headers={**headers, 'X-ModelScope-Task-Type': 'image_generation'})
                result.raise_for_status()
            except httpx.HTTPError as exc:
                if AGENT_IMAGE_ATTEMPT.get():
                    exc.upstream_task_id = task_id
                raise
            data = result.json()
            last_payload = data
            status = str(data.get('task_status') or '').upper()
            if status == 'SUCCEED':
                images = data.get('output_images') or []
                if not images:
                    raise HTTPException(status_code=502, detail=f'ModelScope 成功但没有返回图片：{data}')
                return ({'type': 'url', 'value': images[0]}, data)
            if status in {'FAILED', 'FAIL', 'ERROR', 'CANCELED', 'CANCELLED', 'TIMEOUT', 'REVOKED'}:
                detail = data.get('error_info') or data.get('message') or data.get('detail') or str(data)
                raise HTTPException(status_code=502, detail=f'ModelScope 任务失败：{detail}')
        raise HTTPException(status_code=504, detail=f'ModelScope 生图任务超时：{last_payload}')

def is_comfyui_provider(provider) -> bool:
    return provider_protocol(provider) == 'comfyui'


def comfyui_api_root(provider) -> str:
    """ComfyUI 根地址。它是会话式多端点接口（/prompt、/history、/view、/upload/image、/queue），
    换机器/容器只改 base_url，不需要按端点分别配置。"""
    root = str((provider or {}).get('base_url') or '').strip().rstrip('/')
    if root:
        return root
    return str(COMFYUI_DEFAULT_BASE_URL or 'http://127.0.0.1:8188').strip().rstrip('/')


def comfyui_node_errors_text(raw, limit: int = 3) -> str:
    """把 /prompt 的 node_errors 翻成一句话。常见失败：尺寸不是 8 的倍数、模型文件名不存在、clip type 不是 minimax。"""
    parts = []
    for node_id, info in (raw or {}).get('node_errors', {}).items():
        messages = []
        for err in (info or {}).get('errors') or []:
            text = str(err.get('message') or err.get('details') or '').strip()
            if text:
                messages.append(text)
        label = str((info or {}).get('class_type') or '').strip()
        detail = '；'.join(messages) or '参数不合法'
        parts.append(f'节点 {node_id}（{label}）：{detail}' if label else f'节点 {node_id}：{detail}')
        if len(parts) >= limit:
            break
    return '；'.join(parts)


def comfyui_execution_error_text(status) -> str:
    for message in (status or {}).get('messages') or []:
        if isinstance(message, (list, tuple)) and len(message) > 1 and str(message[0]) == 'execution_error':
            info = message[1] or {}
            text = str(info.get('exception_message') or '').strip()
            node_id = str(info.get('node_id') or '').strip()
            if text:
                return f'节点 {node_id}: {text}' if node_id else text
    return str((status or {}).get('status_str') or '未知错误')


async def comfyui_queue_position(client, root: str, prompt_id: str):
    """队列只影响进度文案，探测失败不能掩盖任务的主要错误。"""
    try:
        response = await client.get(f'{root}/queue')
        if response.status_code != 200:
            return None
        data = response.json()
        if not isinstance(data, dict):
            return None
        running = data.get('queue_running')
        pending = data.get('queue_pending')
        if not isinstance(running, list) or not isinstance(pending, list):
            return None
    except Exception:
        return None
    for index, item in enumerate(pending):
        if isinstance(item, (list, tuple)) and len(item) > 1 and str(item[1]) == prompt_id:
            return len(pending) - index
    for item in running:
        if isinstance(item, (list, tuple)) and len(item) > 1 and str(item[1]) == prompt_id:
            return 0
    return None


def comfyui_reference_source_path(ref) -> str:
    """把参考图解析成本地文件路径（进程内，不联网）。

    画布给本地提供方的参考图是项目媒体相对 URL（`/api/project-library/{pid}/media/{aid}`）。
    之前这里对非 data URL 一律 `client.get(ref_url)` 回打自己，而项目媒体接口有适配器作用域网关，
    进程内直连必然 403（`require_project_media_adapter_scope`）——这就是「参考图传不过去」的根因。
    现在全部走 store / 本地媒体解析，只有真正的外部 http(s) 外链才允许下网。
    """
    item = ref if isinstance(ref, dict) else {'url': ref}
    for key in ('path', 'source_path'):
        candidate = str(item.get(key) or '').strip()
        if candidate and os.path.isfile(candidate):
            return candidate
    value = str(item.get('url') or '').strip()
    if not value:
        return ''
    if value.startswith('/api/project-library/'):
        parts = value.split('?', 1)[0].split('/')
        if len(parts) >= 6 and parts[3] and parts[5]:
            try:
                record = _svc.project_store_call('media_record', parts[3], parts[5])
            except Exception:
                record = {}
            record_path = str((record or {}).get('path') or '').strip()
            if record_path and os.path.isfile(record_path):
                return record_path
    try:
        local_path = _svc.local_media_adapter_path(value, 'image')
    except Exception:
        # 项目媒体句柄在这里会被作用域网关拒（require_project_media_adapter_scope），
        # 我们本来就不打算用它解析项目媒体，所以当“没解析到”处理。
        local_path = ''
    if local_path and os.path.isfile(local_path):
        return local_path
    return ''


def comfyui_resize_to_edit_target(img, resolution=''):
    """参考图 → 官方图生图工作流的尺寸策略（image_minimax_h3_image_edit.json）。

    官方链路是 `ResizeImageMaskNode('scale total pixels', 4MP)` →
    `ResizeImageMaskNode('scale to multiple', 32)` → 节点 4 的 images.image_1，
    同时把缩完的尺寸经 GetImageSize 回填到节点 4 的 width/height。
    我们把这层预处理搬到客户端做：张量一模一样，但不用依赖 DynamicCombo 节点的序列化形状。
    关键点：参考图是“缩到”目标像素量，不是笼统缩到 1536——后者与 latent 尺寸对不上，
    出图会跑出画外/变形（这就是“生的图都不对”的根因）。
    """
    target_width, target_height = comfyui_edit_target_size(img.width, img.height, resolution)
    if (img.width, img.height) != (target_width, target_height):
        img = img.resize((target_width, target_height), Image.LANCZOS)
    return img, (target_width, target_height)


def comfyui_encode_reference(img, lossless=False):
    """参考图编码。源图是 PNG（截图/透明图/无损原图）时保持无损，不额外压一道 JPEG。

    走 JPEG 只在源图本来就是有损格式时；质量默认 95（`COMFYUI_REFERENCE_JPEG_QUALITY`）。
    """
    if img.mode not in ('RGB', 'RGBA'):
        img = img.convert('RGB')
    buf = BytesIO()
    if img.mode == 'RGBA' or lossless:
        img.save(buf, format='PNG', optimize=True)
        return buf.getvalue(), 'image/png'
    img.save(buf, format='JPEG', quality=COMFYUI_REFERENCE_JPEG_QUALITY, optimize=True)
    return buf.getvalue(), 'image/jpeg'


def comfyui_source_is_png(path):
    """看文件头判断源图是不是 PNG（比看扩展名靠谱：画布导出的临时图、项目媒体都没有扩展名）。"""
    try:
        with open(path, 'rb') as handle:
            return handle.read(8) == b'\x89PNG\r\n\x1a\n'
    except OSError:
        return False


def comfyui_reference_image_bytes(path, resolution=''):
    """读参考图并按官方策略缩到面积档 + 对齐 32，返回 (bytes, mime, (w, h))。"""
    try:
        with Image.open(path) as img:
            img.load()
            resized, size = comfyui_resize_to_edit_target(img, resolution)
            raw, mime = comfyui_encode_reference(resized, lossless=comfyui_source_is_png(path))
            return raw, mime, size
    except Exception:
        with open(path, 'rb') as handle:
            return handle.read(), 'image/png', (0, 0)


def comfyui_reference_payload(ref, resolution=''):
    """参考图 → ComfyUI 上传载荷。返回 (payload, (w, h))；payload 为 None 时 w/h 为 (0, 0)。"""
    item = ref if isinstance(ref, dict) else {'url': ref}
    value = str(item.get('url') or '').strip()
    if value.startswith('data:') and ';base64,' in value:
        header, encoded = value.split(';base64,', 1)
        mime = header.split(':', 1)[1].split(';', 1)[0] if ':' in header else 'image/png'
        try:
            raw = base64.b64decode(encoded)
        except Exception:
            return None, (0, 0)
        try:
            with Image.open(BytesIO(raw)) as img:
                img.load()
                resized, size = comfyui_resize_to_edit_target(img, resolution)
                shrunk, shrunk_mime = comfyui_encode_reference(resized, lossless=mime in ('image/png', 'image/webp'))
        except Exception:
            return apimart_upload_payload_from_bytes(raw, mime, name_hint='canvas_ref'), (0, 0)
        return apimart_upload_payload_from_bytes(shrunk, shrunk_mime, name_hint='canvas_ref'), size
    path = comfyui_reference_source_path(item)
    if path:
        raw, mime, size = comfyui_reference_image_bytes(path, resolution)
        return apimart_upload_payload_from_bytes(raw, mime, name_hint='canvas_ref'), size
    return None, (0, 0)


def comfyui_reference_local_size(ref, resolution=''):
    """只看尺寸不落字节：给多参考图定主尺寸用（官方取 image_1 的几何）。"""
    item = ref if isinstance(ref, dict) else {'url': ref}
    path = comfyui_reference_source_path(item)
    if not path:
        return (0, 0)
    try:
        with Image.open(path) as img:
            return comfyui_edit_target_size(img.width, img.height, resolution)
    except Exception:
        return (0, 0)


async def comfyui_cancel_prompt(client, root: str, prompt_id: str):
    """全局 interrupt 只能用于队列明确报告正在运行的本任务，ACK 也不证明已停止。"""
    failures = []
    unknown = []
    try:
        deleted = await client.post(f'{root}/queue', json={'delete': [str(prompt_id)]})
        if not 200 <= deleted.status_code < 300:
            failures.append(f'删除队列请求失败 HTTP {deleted.status_code}')
    except Exception:
        failures.append('删除队列请求失败')
    try:
        queue = await client.get(f'{root}/queue')
        if queue.status_code != 200:
            raise ValueError('queue unavailable')
        data = queue.json()
        if not isinstance(data, dict):
            raise ValueError('invalid queue')
        ids = {}
        for key in ('queue_running', 'queue_pending'):
            rows = data.get(key)
            if not isinstance(rows, list) or any(not isinstance(row, (list, tuple)) or len(row) < 2 for row in rows):
                raise ValueError('invalid queue rows')
            ids[key] = [str(row[1]) for row in rows]
    except Exception:
        unknown.append('无法查询或解析远端队列')
    else:
        if str(prompt_id) in ids['queue_running']:
            try:
                interrupted = await client.post(f'{root}/interrupt')
                if not 200 <= interrupted.status_code < 300:
                    failures.append(f'中断请求失败 HTTP {interrupted.status_code}')
                else:
                    unknown.append('已请求中断，停止状态未知')
            except Exception:
                failures.append('中断请求失败')
        elif str(prompt_id) in ids['queue_pending']:
            unknown.append('远端队列仍有本任务')
    if failures or unknown:
        state = 'failed' if failures else 'unknown'
        label = '撤单失败' if failures else '撤单结果未知'
        return state, f'{label}（{"；".join(failures + unknown)}），无法确认已从队列撤单；请检查远端队列。'
    return 'success', '已从队列撤单（队列查询未发现本任务；产物仍可能已落盘）。'


class ComfyuiOutOfMemoryError(HTTPException):
    """ComfyUI 显存不足。这不是参数错，也不是随机失败：调用方释放显存后可以且应该重跑一次。"""

    def __init__(self, detail: str = '', status_code: int = 502):
        super().__init__(status_code=status_code, detail=detail)


async def comfyui_free_memory(client, root: str) -> None:
    """让 ComfyUI 卸载模型并释放缓存显存（POST /free）。失败无所谓，只是尽力。"""
    try:
        await client.post(f'{root}/free', json={'unload_models': True, 'free_memory': True})
    except Exception:
        pass


def _comfyui_redact_error(error, key):
    values = {str(key or ''), bearer_auth_value(key), strip_auth_scheme(key)} - {''}
    for value in sorted(values, key=len, reverse=True):
        error.detail = str(error.detail).replace(value, '[redacted]')
    return error


def _comfyui_error(detail, status=502, *, prompt_id='', uncertain=False, code=None):
    if prompt_id and f'prompt_id={prompt_id}' not in detail:
        detail = f'{detail}（prompt_id={prompt_id}）'
    error = (UpstreamImageFailure(detail, status=status, uncertain=uncertain or bool(prompt_id), code=code)
             if AGENT_IMAGE_ATTEMPT.get() else HTTPException(status_code=status, detail=detail))
    if prompt_id:
        error.upstream_task_id = prompt_id
    return error


def _comfyui_transport_error(exc, stage, *, prompt_id=''):
    # 原始 HTTP 异常可能含密钥或鉴权 URL，公开错误及其异常链都不能照搬。
    if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)):
        return _comfyui_error(f'ComfyUI {stage}连接失败：无法建立连接，请确认 ComfyUI 已启动、网络可达及 Base URL 正确。', 503, prompt_id=prompt_id)
    if isinstance(exc, httpx.TimeoutException):
        detail = f'ComfyUI {stage}超时'
        if stage == '提交':
            detail += '，任务可能已入队，请先检查 ComfyUI 队列再决定是否重试；本适配器不自动重提。'
        elif stage == '取图':
            detail += '，请检查 ComfyUI output/MiniMax-H3-Image/ 目录；本适配器不自动重提。'
        return _comfyui_error(detail, 504, prompt_id=prompt_id, uncertain=stage == '提交')
    detail = f'ComfyUI {stage}网络请求失败'
    if stage == '提交':
        detail += '，任务可能已入队，请先检查 ComfyUI 队列；本适配器不自动重提。'
    return _comfyui_error(detail, prompt_id=prompt_id, uncertain=stage == '提交')


def _comfyui_check_response(response, stage, *, prompt_id=''):
    status = response.status_code
    if status == 200:
        return
    if status in (401, 403):
        detail, public_status = '鉴权失败，请检查 API Key', status
    elif status >= 500:
        detail, public_status = '服务不可用', 503
    else:
        detail, public_status = '请求失败，请检查 Base URL', 502
    error = _comfyui_error(f'ComfyUI {stage}{detail}（HTTP {status}）。', public_status, prompt_id=prompt_id)
    if isinstance(error, UpstreamImageFailure):
        upstream = response_failure(response, uncertain=bool(prompt_id))
        error.upstream_status = upstream.upstream_status
        error.error_code = upstream.error_code
        error.retry_after = upstream.retry_after
        error.uncertain = upstream.uncertain
    raise error


def _comfyui_json_object(response, stage, *, prompt_id=''):
    try:
        raw = response.json()
        if not isinstance(raw, dict):
            raise ValueError('not an object')
        return raw
    except (ValueError, TypeError):
        raise _comfyui_error(f'ComfyUI {stage}响应不是 ComfyUI 数据（可能是 HTML 或无效 JSON），请检查 Base URL。',
                             prompt_id=prompt_id, uncertain=stage == '提交') from None


def _comfyui_history_entry(response, prompt_id):
    context = f'查询任务状态（prompt_id={prompt_id}）'
    _comfyui_check_response(response, '查询任务状态', prompt_id=prompt_id)
    try:
        raw = response.json()
        if not isinstance(raw, dict) or (raw and prompt_id not in raw):
            raise ValueError('invalid history')
        entry = raw.get(prompt_id, {})
        if not isinstance(entry, dict):
            raise ValueError('invalid entry')
        status = entry.get('status', {})
        if not isinstance(status, dict) or not isinstance(entry.get('outputs', {}), dict):
            raise ValueError('invalid status or outputs')
        if not isinstance(status.get('status_str', ''), str) or not isinstance(status.get('messages', []), list):
            raise ValueError('invalid status fields')
        for message in status.get('messages', []):
            if not isinstance(message, (list, tuple)) or len(message) < 2 or not isinstance(message[1], dict):
                raise ValueError('invalid execution message')
        for node in entry.get('outputs', {}).values():
            if not isinstance(node, dict) or not isinstance(node.get('images', []), list):
                raise ValueError('invalid output')
            for image in node.get('images', []):
                if not isinstance(image, dict) or not isinstance(image.get('filename'), str) or not image['filename'].strip():
                    raise ValueError('invalid image')
                if not isinstance(image.get('metadata', {}), dict):
                    raise ValueError('invalid image metadata')
    except (ValueError, TypeError):
        raise _comfyui_error(f'ComfyUI {context}响应不是 ComfyUI history 数据（可能是 HTML 或无效 JSON），请检查 Base URL。', prompt_id=prompt_id) from None
    return entry


async def comfyui_wait_for_images(client, root, prompt_id, started, report, *, width, height, references):
    """异常退出时尝试撤单；远端队列才是任务是否停止的真源。"""
    deadline = started + COMFYUI_IMAGE_TASK_TIMEOUT
    next_queue_at = started + COMFYUI_IMAGE_QUEUE_INTERVAL
    queue_position = None
    completed = False
    try:
        while True:
            now = time.monotonic()
            if now >= deadline:
                raise _comfyui_error(
                    f'ComfyUI 生图总等待超时（已等 {int(now - started)} 秒，prompt_id={prompt_id}）。'
                    '若产物已落盘，可在 ComfyUI 的 output/MiniMax-H3-Image/ 目录里找到；本适配器不自动重提。',
                    504, prompt_id=prompt_id,
                )
            try:
                history = await client.get(f'{root}/history/{prompt_id}')
            except httpx.HTTPError as exc:
                raise _comfyui_transport_error(exc, '查询任务状态', prompt_id=prompt_id) from None
            entry = _comfyui_history_entry(history, prompt_id)
            if entry:
                status = entry.get('status') or {}
                if str(status.get('status_str') or '').strip().lower() == 'error':
                    raw_error = comfyui_execution_error_text(status)
                    out_of_memory = 'exceed allowed memory' in raw_error or 'out of memory' in raw_error.lower()
                    if out_of_memory:
                        raise ComfyuiOutOfMemoryError(
                            detail=(
                                f'ComfyUI 执行失败：{raw_error}'
                                '（显存不够：请把画布的面积档调低一档，或去掉参考图）'
                            ),
                        )
                    raise HTTPException(status_code=502, detail=f'ComfyUI 执行失败：{raw_error}')
                images = [
                    image
                    for node in (entry.get('outputs') or {}).values()
                    for image in ((node or {}).get('images') or [])
                    if isinstance(image, dict) and image.get('filename')
                ]
                if images:
                    completed = True
                    return images, queue_position
            now = time.monotonic()
            if now >= next_queue_at:
                next_queue_at = now + COMFYUI_IMAGE_QUEUE_INTERVAL
                queue_position = await comfyui_queue_position(client, root, prompt_id)
                report(
                    'provider_generating',
                    queue_position=queue_position,
                    elapsed_ms=int((now - started) * 1000),
                    width=width,
                    height=height,
                    references=references,
                )
            await asyncio.sleep(COMFYUI_IMAGE_POLL_INTERVAL)
    finally:
        if not completed:
            primary_error = sys.exc_info()[1]
            state, detail = await comfyui_cancel_prompt(client, root, prompt_id)
            if primary_error is not None:
                primary_error.comfyui_cancellation_status = state
                primary_error.upstream_task_id = prompt_id
                if isinstance(primary_error, HTTPException):
                    primary_error.detail = f'{primary_error.detail}；{detail}'


async def comfyui_upload_reference(client, root: str, ref, resolution=''):
    """外部参考图不属于服务商 API，下载时必须显式禁用客户端鉴权。"""
    payload, size = comfyui_reference_payload(ref, resolution)
    if not payload:
        # 回环地址可能是未解析的项目媒体句柄，不能绕过适配器作用域再走 HTTP。
        item = ref if isinstance(ref, dict) else {'url': ref}
        external = str(item.get('url') or '').strip()
        if external.startswith(('http://', 'https://')) and '127.0.0.1' not in external and 'localhost' not in external:
            try:
                response = await client.get(external, auth=None)
                response.raise_for_status()
            except httpx.HTTPError as exc:
                raise HTTPException(status_code=400, detail=f'下载外部参考图失败：{external}（{exc}）') from exc
            try:
                with Image.open(BytesIO(response.content)) as img:
                    img.load()
                    resized, size = comfyui_resize_to_edit_target(img, resolution)
                    content, content_type = comfyui_encode_reference(
                        resized, lossless=str(response.headers.get('content-type') or '').split(';')[0].strip() in ('image/png', 'image/webp'),
                    )
            except Exception:
                content, content_type, size = response.content, response.headers.get('content-type', 'image/png'), (0, 0)
            payload = apimart_upload_payload_from_bytes(content, content_type, name_hint='canvas_ref')
        if not payload:
            return '', (0, 0)
    filename, content, content_type = payload
    upload = await client.post(
        f'{root}/upload/image',
        files={'image': (filename, content, content_type)},
        data={'overwrite': 'true', 'type': 'input'},
    )
    _comfyui_check_response(upload, '参考图上传')
    raw = _comfyui_json_object(upload, '参考图上传')
    name = str(raw.get('name') or '').strip()
    if not name:
        raise _comfyui_error('ComfyUI 参考图上传响应未返回文件名。')
    subfolder = str(raw.get('subfolder') or '').strip().strip('/')
    return (f'{subfolder}/{name}' if subfolder else name), size


class _ComfyuiBearerAuth(httpx.Auth):
    """鉴权绑定完整 origin，不能用会被外部参考图下载复用的客户端默认头。"""
    def __init__(self, root, value):
        url = httpx.URL(root)
        self._origin = (url.scheme, url.host, url.port)
        self._value = '' if str(value or '').strip().lower() == 'bearer' else bearer_auth_value(value)

    def auth_flow(self, request):
        url = request.url
        if self._value and (url.scheme, url.host, url.port) == self._origin:
            request.headers['Authorization'] = self._value
        yield request


async def generate_comfyui_provider_image(prompt, size, model, reference_images=None, provider=None, image_parameters=None, progress_callback=None):
    """ComfyUI 提交不幂等；除已确认的 OOM 腾显存一次外，不自动重提。"""
    def report(phase, **details):
        if callable(progress_callback):
            try:
                progress_callback(phase, **details)
            except Exception:
                pass

    clean_prompt = str(prompt or '').strip()
    if not clean_prompt:
        raise HTTPException(status_code=400, detail='提示词不能为空。')
    explicit = dict(image_parameters or {})
    # 先把分辨率档归一化成具体档位再往下传：下游（尺寸表 / 参考图缩放量）都只认 1k/2k/4k，
    # 而画布不同入口会传 '1K'、'1k'、'low'、'medium'、'' 甚至不带，直接透传会让用户选了的档位静默失效。
    resolution = comfyui_resolution_tier(explicit.get('resolution'), size)
    width, height = comfyui_h3_resolution(explicit.get('aspect_ratio'), resolution, size)
    refs = [
        ref
        for ref in (reference_images or [])
        if isinstance(ref, dict) and (str(ref.get('url') or '').strip() or str(ref.get('path') or '').strip())
    ][:COMFYUI_MAX_REFERENCES]
    root = comfyui_api_root(provider)
    started = time.monotonic()
    timeout = httpx.Timeout(connect=10.0, read=max(COMFYUI_IMAGE_TASK_TIMEOUT, 60.0), write=COMFYUI_UPLOAD_TIMEOUT, pool=10.0)
    provider_key = str((provider or {}).get('api_key') or '').strip()
    if not provider_key and (provider or {}).get('id'):
        provider_key = _svc._main('provider_env_key_value')(provider['id'])
    from app.services.image_transport import shared_tls_context
    async with httpx.AsyncClient(timeout=timeout, auth=_ComfyuiBearerAuth(root, provider_key), verify=await shared_tls_context()) as client:
        names = []
        reference_size = (0, 0)
        for index, ref in enumerate(refs, start=1):
            report('uploading', bytes_done=index - 1, bytes_total=len(refs))
            try:
                name, ref_size = await comfyui_upload_reference(client, root, ref, resolution)
            except (HTTPException, httpx.HTTPError) as exc:
                error = _comfyui_transport_error(exc, '参考图上传') if isinstance(exc, httpx.HTTPError) else exc
                error = _comfyui_redact_error(error, provider_key)
                if AGENT_IMAGE_ATTEMPT.get():
                    raise UpstreamImageFailure(f'参考图 {index} 上传失败：{error.detail}', status=error.status_code, code='ref_upload_failed') from None
                raise error from None
            if not name and AGENT_IMAGE_ATTEMPT.get():
                raise UpstreamImageFailure(f'参考图 {index} 上传失败', code='ref_upload_failed')
            if name:
                names.append(name)
                if index == 1:
                    reference_size = ref_size
        if refs and not names:
            raise HTTPException(
                status_code=400,
                detail=(
                    '参考图无法交给本地 ComfyUI：只支持项目媒体、应用本地图片、data URL 与公网 http(s) 链接。'
                    '如果这张图刚在画布上传，请确认它在项目媒体库里仍然存在。'
                ),
            )
        if names and comfyui_ratio_is_auto(explicit.get('aspect_ratio')) and reference_size[0] and reference_size[1]:
            # 显式比例优先于参考图尺寸，只有 auto 才跟随参考图。
            width, height = reference_size
        submitted_prompt = clean_prompt
        if names and '<Picture' not in clean_prompt:
            # 节点靠 <Picture n> 指代参考图；未点名时可能忽略参考图。
            submitted_prompt = f'Edit <Picture 1>. {clean_prompt}'
        graph = comfyui_h3_workflow(
            submitted_prompt,
            width,
            height,
            reference_names=names,
            pe_enabled=comfyui_pe_enabled(width, height, resolution),
        )
        logger.info(
            'comfyui submit: %sx%s refs=%s pe=%s prompt_chars=%s',
            width, height, len(names), graph['61']['inputs']['value'], len(submitted_prompt),
        )
        report('provider_generating', queue_position=None, width=width, height=height, references=len(names))

        async def submit_graph() -> str:
            try:
                submit = await client.post(f'{root}/prompt', json={'prompt': graph, 'client_id': f'canvas-{uuid.uuid4().hex[:12]}'})
            except httpx.HTTPError as exc:
                raise _comfyui_transport_error(exc, '提交') from None
            if submit.status_code != 200:
                if AGENT_IMAGE_ATTEMPT.get():
                    error = response_failure(submit)
                    error.detail = f'ComfyUI 提交失败（HTTP {submit.status_code}）：{error.detail}'
                    raise _comfyui_redact_error(error, provider_key)
                if submit.status_code in (401, 403) or submit.status_code >= 500:
                    _comfyui_check_response(submit, '提交')
                try:
                    error_raw = submit.json() or {}
                except Exception:
                    error_raw = {}
                error_raw = error_raw if isinstance(error_raw, dict) else {}
                detail = comfyui_node_errors_text(error_raw) or str(error_raw.get('error') or submit.text[:300])
                raise _comfyui_redact_error(HTTPException(status_code=502, detail=f'ComfyUI 拒绝该工作流：{detail}'), provider_key)
            submitted = _comfyui_json_object(submit, '提交')
            submitted_id = str(submitted.get('prompt_id') or '').strip()
            if not submitted_id:
                raise _comfyui_error('ComfyUI 提交响应未返回 prompt_id，任务可能已入队，请先检查 ComfyUI 队列；本适配器不自动重提。', uncertain=True)
            return submitted_id

        async def run_once():
            submitted_id = await submit_graph()
            mark_accepted()
            try:
                result = await comfyui_wait_for_images(
                    client, root, submitted_id, started, report, width=width, height=height, references=len(names),
                )
            except HTTPException as exc:
                raise _comfyui_redact_error(exc, provider_key)
            return submitted_id, result

        try:
            prompt_id, (images, queue_position) = await run_once()
        except ComfyuiOutOfMemoryError:
            if AGENT_IMAGE_ATTEMPT.get():
                raise
            # 显存不够多半是前面的任务把缓存吃成碎片，不是这张图本身跑不动。
            # 让 ComfyUI 卸掉模型、释放缓存，然后同图重跑一次——只重试这一次，第二次还不行就把错抛出去。
            await comfyui_free_memory(client, root)
            report('provider_generating', queue_position=None, width=width, height=height, references=len(names))
            prompt_id, (images, queue_position) = await run_once()
        image = images[0]
        logger.info(
            'comfyui done: prompt_id=%s elapsed=%.1fs size=%sx%s',
            prompt_id, time.monotonic() - started, width, height,
        )
        # 节点可能再次对齐边长，回填产物元数据而非仅回显请求尺寸。
        metadata = image.get('metadata') or {}
        try:
            actual_width = int(metadata.get('width') or 0) or width
            actual_height = int(metadata.get('height') or 0) or height
        except (TypeError, ValueError):
            actual_width, actual_height = width, height
        try:
            view = await client.get(
                f'{root}/view',
                params={
                    'filename': image.get('filename') or '',
                    'subfolder': image.get('subfolder') or '',
                    'type': image.get('type') or 'output',
                },
            )
        except httpx.HTTPError as exc:
            raise _comfyui_transport_error(exc, '取图', prompt_id=prompt_id) from None
        _comfyui_check_response(view, '取图', prompt_id=prompt_id)
        content = view.content or b''
        if not content:
            raise _comfyui_error('ComfyUI 取图返回了空图片。', prompt_id=prompt_id)
        report('receiving', bytes_done=len(content), bytes_total=len(content))
        data = {
            'prompt_id': prompt_id,
            'image': image,
            'width': actual_width,
            'height': actual_height,
            'requested_width': width,
            'requested_height': height,
            'bytes': len(content),
            'elapsed_ms': int((time.monotonic() - started) * 1000),
            'queue_position': queue_position,
            'references': len(names),
            'prompt_prefixed': submitted_prompt != clean_prompt,
            'status': 'success',
        }
        # 4K PNG 常常 20MB+，再 base64 一轮就是 27MB 的 JSON——画布卡死/超时多半在这里。
        # 对齐 codex / gemini-cli 等本地提供方：落盘到 output 目录，只回一个本地 URL。
        output_url = ''
        try:
            output_dir = str(_svc._main('OUTPUT_OUTPUT_DIR') or '').strip()
            if output_dir:
                os.makedirs(output_dir, exist_ok=True)
                target = os.path.join(output_dir, f'comfyui-{time.strftime("%Y%m%d-%H%M%S")}-{uuid.uuid4().hex[:6]}.png')
                with open(target, 'wb') as handle:
                    handle.write(content)
                output_url = str(_svc.codex_output_url_from_path(target) or '')
                if output_url:
                    data['output_path'] = target
        except Exception:
            output_url = ''
        if output_url:
            return ({'type': 'url', 'value': output_url}, data)
        return ({'type': 'b64', 'value': base64.b64encode(content).decode('ascii')}, data)


async def wait_for_runninghub_image_task(client, provider, task_id):
    query_url = runninghub_openapi_url(provider, 'query')
    deadline = time.monotonic() + 1800
    last_payload = None
    while time.monotonic() < deadline:
        await asyncio.sleep(2)
        response = await client.post(query_url, headers=_svc.runninghub_api_headers(provider), json={'taskId': task_id})
        response.raise_for_status()
        raw = response.json()
        last_payload = raw
        status = runninghub_query_status(raw)
        if status in {'success', 'succeeded', 'completed', 'complete', 'finished', 'finish', 'done', '3'}:
            return raw
        if status in {'failed', 'fail', 'error', 'canceled', 'cancelled', '4'}:
            raise HTTPException(status_code=502, detail=f'RunningHub 任务失败：{raw}')
        try:
            return {'data': {'results': [runninghub_extract_image(raw)]}}
        except HTTPException:
            pass
    raise HTTPException(status_code=504, detail=f'RunningHub 生图任务超时：{last_payload}')

async def generate_runninghub_entry_image(prompt, size, model, reference_images, provider, entry, image_parameters=None):
    """运行 RunningHub 在线 AI 应用并返回首张图片结果。"""
    entry_id = entry['id']
    fields = rh_sort_fields([f for f in entry.get('fields') or [] if isinstance(f, dict) and f.get('enabled') is True])
    idx_map = rh_field_indexes(fields)
    use_wallet = False
    timeout = httpx.Timeout(connect=20.0, read=1800.0, write=240.0, pool=20.0)
    explicit = image_parameters if isinstance(image_parameters, dict) else {}
    aspect = str(explicit.get('aspect_ratio') or '') or runninghub_aspect_from_size(size, '')
    resolution = str(explicit.get('resolution') or '') or runninghub_resolution_from_size(size, '')
    parsed_width, parsed_height = parse_size_pair(size)
    width = explicit.get('width') if explicit.get('width') is not None else parsed_width
    height = explicit.get('height') if explicit.get('height') is not None else parsed_height

    def requested_size_field_value(field):
        names = {str(field.get('fieldName') or '').strip().lower(), str(field.get('fieldKey') or '').strip().lower(), str(field.get('label') or '').strip().lower()}
        if aspect and names & {'aspectratio', 'aspect_ratio', 'ratio'}:
            return runninghub_schema_value(field, aspect)
        if resolution and 'resolution' in names:
            return runninghub_schema_value(field, resolution)
        if width and 'width' in names:
            return width
        if height and 'height' in names:
            return height
        return None
    from app.services.image_transport import shared_tls_context
    async with _create_image_transport_client(provider, client_factory=httpx.AsyncClient, phase_tag='generate', max_upload_retries=2, timeout=timeout, target_url=runninghub_endpoint_url(provider, ''), direct=load_upstream_direct(), verify=await shared_tls_context()) as client:
        uploaded = []
        for ref in (reference_images or [])[:ONLINE_IMAGE_REFERENCE_MAX]:
            ref_url = ref.get('url') if isinstance(ref, dict) else ref
            if not ref_url:
                continue
            file_name = await _svc._main('runninghub_upload_local_to_filename')(client, provider, ref_url, use_wallet)
            if file_name:
                uploaded.append(file_name)
        node_info_list = []
        prompt_text = str(prompt or '').strip()
        for field in fields:
            node_id = str(field.get('nodeId') or '').strip()
            field_name = str(field.get('fieldName') or '').strip()
            if not node_id or not field_name:
                continue
            kind_f = rh_field_kind(field)
            if kind_f in ('image', 'video', 'audio'):
                if kind_f != 'image':
                    continue
                index = idx_map.get((node_id, field_name), 0)
                value = uploaded[index] if index < len(uploaded) else ''
                if not value:
                    if field.get('required') is True:
                        value = rh_default_value(field)
                        if not value:
                            continue
                    else:
                        continue
                node_info_list.append({'nodeId': node_id, 'fieldName': field_name, 'fieldValue': value})
            elif rh_field_role(field) == 'prompt':
                value = prompt_text or rh_default_value(field)
                node_info_list.append({'nodeId': node_id, 'fieldName': field_name, 'fieldValue': value})
            elif kind_f == 'number' and field.get('random_enabled') is True:
                node_info_list.append({'nodeId': node_id, 'fieldName': field_name, 'fieldValue': rh_random_field_value(field)})
            else:
                value = requested_size_field_value(field)
                if value is None:
                    value = rh_default_value(field)
                node_info_list.append({'nodeId': node_id, 'fieldName': field_name, 'fieldValue': value})
        api_key = _svc.runninghub_api_key(provider, use_wallet=use_wallet)
        submit_url = runninghub_endpoint_url(provider, '/task/openapi/ai-app/run')
        body = {'apiKey': api_key, 'webappId': entry_id, 'nodeInfoList': node_info_list}
        response = await client.post(submit_url, headers=_svc.runninghub_app_headers(True, use_wallet), json=body)
        if AGENT_IMAGE_ATTEMPT.get():
            response.raise_for_status()
        raw = response.json()
        if not (isinstance(raw, dict) and raw.get('code') in (0, '0')):
            raise HTTPException(status_code=502, detail=(raw.get('msg') if isinstance(raw, dict) else '') or f'RunningHub 提交失败：{raw}')
        task_id = raw.get('data', {}).get('taskId') if isinstance(raw.get('data'), dict) else ''
        if not task_id:
            raise HTTPException(status_code=502, detail=f'RunningHub 未返回 taskId：{raw}')
        mark_accepted()
        query_url = runninghub_endpoint_url(provider, '/task/openapi/outputs')
        deadline = time.monotonic() + 1800
        last_payload = None
        while time.monotonic() < deadline:
            await asyncio.sleep(2.5)
            query_response = await client.post(query_url, headers=_svc.runninghub_app_headers(True), json={'apiKey': api_key, 'taskId': task_id})
            query_raw = query_response.json()
            last_payload = query_raw
            code = query_raw.get('code') if isinstance(query_raw, dict) else None
            if code in (0, '0'):
                outputs = runninghub_extract_outputs(query_raw.get('data'))
                for remote in outputs:
                    if str(remote or '').startswith(('http://', 'https://', '/output/', '/assets/')):
                        return ({'type': 'url', 'value': str(remote)}, query_raw)
                raise HTTPException(status_code=502, detail=f'RunningHub 任务无图片输出：{query_raw}')
            if code in (805, '805'):
                raise HTTPException(status_code=502, detail=f'RunningHub 任务失败：{runninghub_fail_reason(query_raw) or query_raw}')
        raise HTTPException(status_code=504, detail=f'RunningHub 任务超时：{last_payload}')

async def generate_runninghub_provider_image(prompt, size, model, reference_images=None, provider=None, image_parameters=None):
    entry = runninghub_entry_config_from_model(provider, model)
    if entry:
        return await generate_runninghub_entry_image(prompt, size, model, reference_images, provider, entry, image_parameters)
    model_def = await _svc._main('runninghub_model_definition')(provider, model)
    endpoint = runninghub_task_endpoint(provider, model_def.get('endpoint') or model)
    params = model_def.get('params') if isinstance(model_def.get('params'), list) else []
    explicit = image_parameters if isinstance(image_parameters, dict) else {}
    aspect = str(explicit.get('aspect_ratio') or '') or runninghub_aspect_from_size(size, '1:1')
    resolution = str(explicit.get('resolution') or '') or runninghub_resolution_from_size(size, '2k')
    body = {'prompt': prompt}
    if runninghub_schema_field(params, 'aspectRatio'):
        field = runninghub_schema_field(params, 'aspectRatio')
        body['aspectRatio'] = runninghub_schema_value(field, aspect)
    elif runninghub_schema_field(params, 'ratio'):
        field = runninghub_schema_field(params, 'ratio')
        body['ratio'] = runninghub_schema_value(field, aspect)
    if runninghub_schema_field(params, 'resolution'):
        field = runninghub_schema_field(params, 'resolution')
        body['resolution'] = runninghub_schema_value(field, resolution)
    parsed_width, parsed_height = parse_size_pair(size)
    width = explicit.get('width') if explicit.get('width') is not None else parsed_width
    height = explicit.get('height') if explicit.get('height') is not None else parsed_height
    if width and height:
        if runninghub_schema_field(params, 'width'):
            body['width'] = width
        if runninghub_schema_field(params, 'height'):
            body['height'] = height
    quality_field = runninghub_schema_field(params, 'quality')
    if quality_field:
        body['quality'] = runninghub_schema_value(quality_field, 'medium')
    from app.services.image_transport import shared_tls_context
    async with _create_image_transport_client(provider, client_factory=httpx.AsyncClient, phase_tag='generate', max_upload_retries=2, timeout=httpx.Timeout(connect=20.0, read=1800.0, write=180.0, pool=20.0), target_url=runninghub_endpoint_url(provider, ''), direct=load_upstream_direct(), verify=await shared_tls_context()) as client:
        image_urls = []
        for ref in (reference_images or [])[:ONLINE_IMAGE_REFERENCE_MAX]:
            url = await _svc.runninghub_upload_reference(client, provider, ref)
            if url:
                image_urls.append(url)
        if image_urls:
            image_field = runninghub_schema_field(params, 'imageUrls', 'imageUrl', 'images', 'image')
            key = str((image_field or {}).get('fieldKey') or 'imageUrls')
            if key.endswith('s') or (image_field or {}).get('multipleInputs') is True:
                body[key] = image_urls
            else:
                body[key] = image_urls[0]
        runninghub_apply_schema_defaults(body, params)
        response = await client.post(endpoint, headers=_svc.runninghub_json_headers(provider), json=body)
        response.raise_for_status()
        raw = response.json()
        try:
            return (runninghub_extract_image(raw), raw)
        except HTTPException:
            task_id = runninghub_extract_task_id(raw)
            if not task_id:
                raise HTTPException(status_code=502, detail=f'RunningHub 未返回 taskId 或图片结果：{raw}')
        mark_accepted()
        try:
            result = await wait_for_runninghub_image_task(client, provider, task_id)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 429:
                # RunningHub queries by POST; a throttled query is not a rejected generation.
                exc.upstream_task_id = task_id
                exc.submission_unknown = True
            raise
        return (runninghub_extract_image(result), result)

async def wait_for_runninghub_openapi_task(client, provider, task_id, output_kind=''):
    query_url = runninghub_openapi_url(provider, 'query')
    deadline = time.monotonic() + 1800
    last_payload = None
    while time.monotonic() < deadline:
        await asyncio.sleep(3)
        response = await client.post(query_url, headers=_svc.runninghub_json_headers(provider), json={'taskId': task_id})
        response.raise_for_status()
        raw = response.json()
        last_payload = raw
        status = runninghub_query_status(raw).upper()
        if status in {'SUCCESS', 'SUCCEEDED', 'COMPLETED', 'COMPLETE', 'FINISHED', 'DONE', '3'}:
            return raw
        if status in {'FAILED', 'FAIL', 'ERROR', 'CANCEL', 'CANCELED', 'CANCELLED', '4'}:
            raise HTTPException(status_code=502, detail=f'RunningHub 任务失败：{runninghub_fail_reason(raw) or raw}')
        if output_kind == 'video' and video_output_urls(raw):
            return raw
    raise HTTPException(status_code=504, detail=f'RunningHub 任务超时：{last_payload or task_id}')

async def generate_runninghub_video(payload, provider):
    model_def = await _svc._main('runninghub_model_definition')(provider, payload.model)
    endpoint = runninghub_task_endpoint(provider, model_def.get('endpoint') or payload.model)
    image_to_video = runninghub_is_image_to_video(payload.model) or runninghub_is_image_to_video(model_def.get('endpoint')) or runninghub_is_image_to_video(endpoint)
    params = model_def.get('params') if isinstance(model_def.get('params'), list) else []
    incompatible = runninghub_video_incompatible_parameters(payload, params, image_to_video=image_to_video)
    if incompatible:
        raise HTTPException(status_code=400, detail={'code': 'unsupported_video_adapter_parameters', 'message': f"{provider.get('name') or provider.get('id') or 'RunningHub'} 不支持本次请求的全部参数", 'incompatible_parameters': incompatible})
    body = {'prompt': str(payload.prompt or '')}
    aspect = str(payload.aspect_ratio or '16:9').strip() or '16:9'
    if runninghub_schema_field(params, 'aspectRatio'):
        field = runninghub_schema_field(params, 'aspectRatio')
        body['aspectRatio'] = runninghub_schema_value(field, aspect)
    if runninghub_schema_field(params, 'ratio'):
        field = runninghub_schema_field(params, 'ratio')
        body['ratio'] = runninghub_schema_value(field, aspect)
    if runninghub_schema_field(params, 'size'):
        field = runninghub_schema_field(params, 'size')
        body['size'] = runninghub_schema_value(field, runninghub_size_for_aspect(aspect))
    if runninghub_schema_field(params, 'duration'):
        field = runninghub_schema_field(params, 'duration')
        body['duration'] = runninghub_schema_value(field, str(max(1, min(60, int(payload.duration or 5)))))
    if runninghub_schema_field(params, 'resolution'):
        field = runninghub_schema_field(params, 'resolution')
        body['resolution'] = runninghub_schema_value(field, str(payload.resolution or '720p').lower())
    if runninghub_schema_field(params, 'generateAudio'):
        body['generateAudio'] = bool(payload.generate_audio)
    if runninghub_schema_field(params, 'watermark'):
        body['watermark'] = bool(payload.watermark)
    from app.services.image_transport import shared_tls_context
    async with _create_upstream_async_client(runninghub_endpoint_url(provider, ''), direct=load_upstream_direct(), timeout=VIDEO_POLL_TIMEOUT, verify=await shared_tls_context()) as client:
        image_refs = []
        for ref in (payload.images or [])[:10]:
            ref_url = getattr(ref, 'url', '') or ''
            if ref_url:
                up = await _svc.runninghub_upload_reference(client, provider, {'url': ref_url})
                if up:
                    image_refs.append({'url': up, 'role': str(getattr(ref, 'role', '') or '').strip().lower()})
        image_urls = [item['url'] for item in image_refs if item.get('url')]
        if image_urls:
            first_url = next((item['url'] for item in image_refs if item.get('role') in {'first_frame', 'first'}), image_urls[0])
            last_url = next((item['url'] for item in image_refs if item.get('role') in {'last_frame', 'last'}), image_urls[1] if len(image_urls) > 1 else '')
            first_field = runninghub_schema_field(params, 'firstFrameUrl', 'first_frame_url', 'firstFrameImage', 'first_frame_image')
            last_field = runninghub_schema_field(params, 'lastFrameUrl', 'last_frame_url', 'lastFrameImage', 'last_frame_image')
            if first_field and first_url:
                body[str(first_field.get('fieldKey'))] = first_url
            if last_field and last_url:
                body[str(last_field.get('fieldKey'))] = last_url
            image_field = runninghub_schema_field(params, 'imageUrls', 'image_urls', 'imageUrl', 'image_url', 'referenceImages', 'referenceImageUrls')
            key = str((image_field or {}).get('fieldKey') or '')
            if key and key in body:
                pass
            elif key and (key.endswith('s') or (image_field or {}).get('multipleInputs') is True):
                body[key] = image_urls
            elif key:
                body[key] = image_urls[0]
            elif image_to_video and 'firstFrameUrl' not in body:
                body['firstFrameUrl'] = first_url
        first_required = runninghub_schema_field(params, 'firstFrameUrl', 'first_frame_url', 'firstFrameImage', 'first_frame_image')
        if runninghub_schema_field_required(first_required) and (not body.get(str(first_required.get('fieldKey') or ''))):
            raise HTTPException(status_code=400, detail='当前 RunningHub 模型是图生视频，需要连接一张首帧图片后再生成。')
        if image_to_video and (not body.get('firstFrameUrl')) and (not image_urls):
            raise HTTPException(status_code=400, detail='当前 RunningHub 模型是图生视频，需要连接一张首帧图片后再生成。')
        runninghub_apply_schema_defaults(body, params)
        response = await client.post(endpoint, headers=_svc.runninghub_json_headers(provider), json=body)
        _raise_video_submit_status(response, provider, payload.prompt)
        raw = response.json()
        task_id = runninghub_extract_task_id(raw)
        if not task_id:
            fail_reason = runninghub_fail_reason(raw)
            if fail_reason:
                raise HTTPException(status_code=502, detail=f'RunningHub 视频接口错误：{fail_reason}')
        result = raw
        if task_id and (not video_output_urls(raw)):
            result = await wait_for_runninghub_openapi_task(client, provider, task_id, 'video')
        urls = video_output_urls(result)
        if not urls:
            outputs = runninghub_extract_outputs(result)
            urls = [url for url in outputs if str(url).startswith(('http://', 'https://', '/output/', '/assets/'))]
        if not urls:
            raise HTTPException(status_code=502, detail=f'RunningHub 视频生成成功但没有返回视频：{result}')
        local_urls = [await _svc._main('save_remote_video_to_output')(url, prefix='rh_video_') for url in urls]
        return {'videos': local_urls, 'task_id': task_id, 'raw': result}

def project_video_all_references(project_id: str, payload: ProjectVideoGenerationRequest) -> List[Dict[str, Any]]:
    return [*_svc._main('project_video_references')(project_id, payload.image_reference_asset_ids, 'image'), *_svc._main('project_video_references')(project_id, payload.video_reference_asset_ids, 'video'), *_svc._main('project_video_references')(project_id, payload.audio_reference_asset_ids, 'audio')]

async def generate_project_video(request_snapshot: VideoGenerationRequest, route, references: List[Dict[str, Any]], provider: Optional[Mapping[str, Any]]=None) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Adapt project-owned references to the existing online video adapters."""
    legacy_payload = project_canvas_video_payload(request_snapshot, route.provider_id, route.model, references)
    requested_count = max(1, int(request_snapshot.count or 1))
    candidates = []
    raw_results = []
    for _ in range(requested_count):
        result = await _svc._main('execute_canvas_video')(legacy_payload, provider) if provider is not None else await _svc._main('canvas_video')(legacy_payload)
        videos = [str(value or '').strip() for value in result.get('videos') or [] if str(value or '').strip()]
        if not videos:
            raise ProjectStoreError('在线模型没有返回视频')
        candidates.extend(({'type': 'url', 'value': value, 'mime_type': content_type_for_path(value)} for value in videos))
        if isinstance(result, dict):
            raw_results.append(result.get('raw') if isinstance(result.get('raw'), dict) else {})
    raw = raw_results[0] if requested_count == 1 else {'results': raw_results}
    return (candidates, raw)

async def execute_project_video_generation(project_id: str, request_snapshot: VideoGenerationRequest, route, references: List[Dict[str, Any]], provider: Optional[Mapping[str, Any]]=None) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Run one adapter call inside a task-owned project-media capability scope."""
    clean_project_id = str(project_id or '').strip()
    if not clean_project_id:
        raise ProjectStoreError('在线视频任务缺少项目标识')
    scope_token = PROJECT_MEDIA_ADAPTER_PROJECT.set(clean_project_id)
    try:
        for item in references:
            adapter_url = item.get('adapter_url') or ''
            require_project_media_adapter_scope(adapter_url)
            _svc._main('project_media_adapter_path')(adapter_url, item.get('kind') or '')
        if provider is None:
            return await _svc._main('generate_project_video')(request_snapshot, route, references)
        return await _svc._main('generate_project_video')(request_snapshot, route, references, provider=provider)
    finally:
        PROJECT_MEDIA_ADAPTER_PROJECT.reset(scope_token)

async def preflight_project_video_providers(request: VideoGenerationRequest, references: List[Dict[str, Any]], providers: List[Dict[str, Any]], *, provider_id: str='', model: str='') -> List[Dict[str, Any]]:
    """Resolve candidate execution blockers before routing can register a task."""
    def resolve(name):
        if name in {'project_video_candidate_execution_incompatible_parameters', 'video_adapter_incompatible_parameters',
                    'runninghub_model_definition', 'route_video_generation'}:
            return _svc._main(name)
        return globals()[name]

    return await _preflight_project_video_candidates(request, references, providers, provider_id=provider_id, model=model, resolve=resolve)


async def _preflight_project_video_candidates(request, references, providers, *, provider_id, model, resolve):
    # Resolve each call at its original point: registry lookup can suspend before the next partial is captured (#518).
    snapshots = resolve('copy').deepcopy(list(providers or []))
    pinned_provider = str(provider_id or '').strip().lower()
    pinned_model = str(model or '').strip()
    for provider_index, provider in enumerate(snapshots):
        current_provider_id = str(provider.get('id') or '').strip().lower()
        if not provider.get('enabled', True) or (pinned_provider and current_provider_id != pinned_provider):
            continue
        remote_schema_failed = False
        for current_model in provider.get('video_models') or []:
            current_model = str(current_model or '').strip()
            if not current_model or (pinned_model and current_model != pinned_model):
                continue
            payload = resolve('project_canvas_video_payload')(request, current_provider_id, current_model, references)
            execution_incompatible = resolve('project_video_candidate_execution_incompatible_parameters')(provider, current_model, references)
            resolve('project_video_mark_candidate_incompatible')(provider, current_model, execution_incompatible)
            if resolve('video_adapter_incompatible_parameters')(payload, provider) or execution_incompatible:
                continue
            if not resolve('is_runninghub_provider')(provider):
                continue
            configured = resolve('runninghub_configured_video_model_definition')(provider, current_model)
            if configured is not None:
                definition = configured
            elif remote_schema_failed:
                resolve('project_video_mark_candidate_incompatible')(provider, current_model, ['adapter_schema'])
                continue
            else:
                try:
                    definition = await resolve('runninghub_model_definition')(provider, current_model)
                except (resolve('HTTPException'), resolve('httpx').HTTPError, OSError, ValueError, KeyError, TypeError):
                    remote_schema_failed = True
                    resolve('project_video_mark_candidate_incompatible')(provider, current_model, ['adapter_schema'])
                    continue
            provider.setdefault('_runninghub_video_model_definitions', {})[current_model] = resolve('copy').deepcopy(definition)
        provider.pop('_runninghub_model_registry', None)
        if not pinned_provider:
            try:
                resolve('route_video_generation')(
                    request, snapshots[:provider_index + 1], model=pinned_model,
                    adapter_incompatible_parameters=resolve('functools').partial(
                        resolve('project_video_adapter_incompatible_parameters'), references=references,
                    ),
                )
            except resolve('ModelRoutingError'):
                pass
            else:
                return snapshots
    return snapshots

def project_video_adapter_incompatible_parameters(request: VideoGenerationRequest, provider: Mapping[str, Any], model: str, *, references: List[Dict[str, Any]]) -> List[str]:
    """Evaluate the real adapter and resolved project references before registration."""
    payload = project_canvas_video_payload(request, str(provider.get('id') or ''), model, references)
    incompatible = _svc._main('video_adapter_incompatible_parameters')(payload, provider)
    incompatible.extend(project_video_candidate_preflight_incompatible_parameters(provider, model))
    if incompatible or not is_runninghub_provider(provider):
        return list(dict.fromkeys(incompatible))
    model_definition = runninghub_configured_video_model_definition(provider, model) or {}
    endpoint = str(model_definition.get('endpoint') or model)
    image_to_video = runninghub_is_image_to_video(model) or runninghub_is_image_to_video(endpoint)
    params = model_definition.get('params') if isinstance(model_definition.get('params'), list) else []
    incompatible.extend(runninghub_video_incompatible_parameters(payload, params, image_to_video=image_to_video))
    return list(dict.fromkeys(incompatible))

async def generate_codex_provider_image_via_gpt_image_2_skill(prompt, size, model, ref_paths=None):
    exe = _svc._main('gpt_image_2_skill_executable')()
    if not exe:
        return None
    ref_paths = [str(path) for path in ref_paths or [] if path and os.path.isfile(str(path))]
    auth_file = _svc.gpt_image_2_skill_auth_file()
    auth_data = gpt_image_2_skill_auth_json(auth_file)
    provider_args, tool_provider = _svc.gpt_image_2_skill_provider_args(auth_file)
    attempts = [(provider_args, tool_provider)]
    fallback_api_key = _svc.gpt_image_2_skill_api_key(auth_data)
    if tool_provider == 'codex' and fallback_api_key:
        attempts.append((['--provider', 'openai', '--api-key', fallback_api_key], 'openai'))
    last_message = ''
    for attempt_index, (attempt_provider_args, attempt_provider) in enumerate(attempts):
        out_path = os.path.join(_svc._main('OUTPUT_OUTPUT_DIR'), f'gpt_image_2_{uuid.uuid4().hex}.png')
        mode = 'edit' if ref_paths else 'generate'
        args = [exe, '--json']
        args.extend(attempt_provider_args)
        args.extend(['images', mode, '--prompt', gpt_image_2_skill_prompt_arg(prompt, size, attempt_provider), '--out', out_path, '--model', gpt_image_2_skill_model_arg(model, attempt_provider), '--format', 'png', '--size', gpt_image_2_skill_size_arg(size, model, prompt, attempt_provider), '--quality', 'high'])
        for path in ref_paths:
            args.extend(['--ref-image', path])
        if ref_paths and attempt_provider == 'openai':
            args.extend(['--input-fidelity', 'high'])
        try:
            proc = await asyncio.create_subprocess_exec(*args, cwd=BASE_DIR, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=codex_timeout())
        except asyncio.TimeoutError as exc:
            try:
                proc.kill()
                await proc.wait()
            except Exception:
                pass
            raise HTTPException(status_code=504, detail='GPT Image 2 Skill 执行超时。可设置 CODEX_CLI_TIMEOUT 增大等待时间。') from exc
        except FileNotFoundError:
            return None
        out_text, err_text = codex_decode_output(stdout, stderr)
        if proc.returncode != 0:
            message = gpt_image_2_skill_failure_message(out_text, err_text, proc.returncode)
            last_message = f'{attempt_provider}: {message}'
            auth_failed = bool(re.search('\\b401\\b|unauthori[sz]ed|access[_ -]?token|api[_ -]?key', message, re.I))
            if attempt_provider == 'codex' and attempt_index + 1 < len(attempts) and auth_failed:
                continue
            if auth_failed:
                return None
            raise HTTPException(status_code=502, detail=f'GPT Image 2 Skill 调用失败：{last_message[:1200]}')
        parsed, reported_paths = parse_gpt_image_2_skill_output(out_text, err_text)
        candidate_paths = []
        if os.path.isfile(out_path):
            candidate_paths.append(out_path)
        candidate_paths.extend([path for path in reported_paths if path and os.path.isfile(path)])
        urls = []
        for path in candidate_paths:
            processed_path = codex_postprocess_image_to_requested_size(path, size, attempt_provider)
            url = _svc.codex_output_url_from_path(processed_path or path)
            if url:
                urls.append(url)
        if not urls:
            status_text = (out_text or err_text or '')[:1200]
            raise HTTPException(status_code=502, detail=f'GPT Image 2 Skill 已返回，但没有在输出目录发现图片：{status_text}')
        return ({'type': 'url', 'value': urls[0]}, {'images': urls, 'text': out_text, 'provider': 'codex', 'tool': 'gpt-image-2-skill', 'tool_provider': attempt_provider, 'raw': parsed or {'stdout': out_text, 'stderr': err_text}})
    raise HTTPException(status_code=502, detail=f'GPT Image 2 Skill 调用失败：{last_message[:1200]}')

async def generate_codex_provider_image(prompt, size, model, reference_images=None, provider=None):
    ref_paths, temp_paths = await _svc.codex_reference_paths(reference_images)
    try:
        skill_result = await generate_codex_provider_image_via_gpt_image_2_skill(prompt, size, model, ref_paths)
        if skill_result:
            return skill_result
        raise HTTPException(status_code=400, detail='未找到 GPT Image 2 helper，OpenAI CLI 生图已禁用 $imagegen 回退。请先安装 gpt-image-2-skill 后再生成图片。')
    finally:
        for path in temp_paths:
            try:
                os.remove(path)
            except Exception:
                pass

async def generate_gemini_cli_provider_image(prompt, size, model, reference_images=None, provider=None):
    ref_paths, temp_paths = await _svc.gemini_cli_reference_paths(reference_images)
    since = time.time()
    try:
        ref_text = ''
        if ref_paths:
            ref_text = '\n参考图片本地路径：\n' + '\n'.join(ref_paths)
        size_context = f"{model or ''} {prompt or ''}"
        image_prompt = f"你正在为萤火画布生成图片。\n任务：{prompt}\n\n{gemini_cli_image_size_instruction(size, size_context)}\n{ref_text}\n\n如果当前 Antigravity CLI/模型支持图片生成或图片编辑，请把最终图片保存到这个本地目录：{_svc._main('OUTPUT_OUTPUT_DIR')}\n文件格式优先 png 或 jpg。只输出最终文件路径和一句简短说明；不要修改项目代码，不要创建额外文档。\n如果你无法真正创建图片文件，请在 60 秒内直接回复“无法生成图片文件”，不要只写计划，也不要持续尝试。"
        raw = await _svc.run_gemini_cli(image_prompt, model=model or GEMINI_CLI_DEFAULT_IMAGE_MODELS[0], timeout=gemini_cli_image_timeout() if is_antigravity_cli(_svc._main('gemini_cli_executable')()) else gemini_cli_timeout(), allow_tools=True)
        files = _svc.codex_output_image_files(since)
        urls = []
        for path in files:
            processed_path = codex_postprocess_image_to_requested_size(path, size, 'gemini-cli')
            url = _svc.codex_output_url_from_path(processed_path or path)
            if url and url not in urls:
                urls.append(url)
        if not urls:
            text = f"{raw.get('text') or raw.get('_stdout') or ''}\n{raw.get('_stderr') or ''}"
            pattern = '([A-Za-z]:\\\\[^\\r\\n\\"\'<>]+\\.(?:png|jpe?g|webp|gif)|/[^\\r\\n\\"\'<>]+\\.(?:png|jpe?g|webp|gif))'
            for match in re.findall(pattern, text, flags=re.I):
                match_path = match.strip()
                processed_path = codex_postprocess_image_to_requested_size(match_path, size, 'gemini-cli')
                url = _svc.codex_output_url_from_path(processed_path or match_path)
                if url and url not in urls:
                    urls.append(url)
        if not urls:
            status_text = (raw.get('text') or raw.get('_stdout') or raw.get('_stderr') or '')[:1200]
            raise HTTPException(status_code=502, detail=f'{_svc.gemini_cli_display_name()} 已返回，但没有在输出目录发现图片：{status_text}')
        return ({'type': 'url', 'value': urls[0]}, {'images': urls, 'text': raw.get('text'), 'provider': 'gemini-cli', 'raw': raw.get('raw')})
    finally:
        for path in temp_paths:
            try:
                os.remove(path)
            except Exception:
                pass

def image_task_url_for_provider(provider, task_id, model=''):
    base_url = (provider.get('base_url') if provider else _svc._main('AI_BASE_URL')).rstrip('/')
    mode = effective_image_request_mode(provider, model) if model else normalize_image_request_mode((provider or {}).get('image_request_mode'))
    if mode == 'openai-video-proxy':
        return f'{base_url}/videos/{task_id}' if base_url.endswith('/v1') else f'{base_url}/v1/videos/{task_id}'
    if is_apimart_provider(provider):
        return f'{base_url}/tasks/{task_id}' if base_url.endswith('/v1') else f'{base_url}/v1/tasks/{task_id}'
    return f'{base_url}/images/tasks/{task_id}' if base_url.endswith('/v1') else f'{base_url}/v1/images/tasks/{task_id}'

async def fetch_image_task_payload(client, task_id, provider=None, model='', *, single_attempt=False, headers=None):
    model_arg = {'model': model} if model else {}
    task_url = image_task_url_for_provider(provider, task_id, **model_arg)
    # Preserve the raw query API's retries; the waiter owns its retry policy and deadline.
    response = await httpx_request_with_transient_retries(
        client, 'GET', task_url, attempts=1 if single_attempt else 3,
        headers=headers if headers is not None else _svc._main('api_headers')(provider=provider, **model_arg))
    if response.status_code == 404:
        # #235: keep not-found in the polling state machine, not a submission retry.
        return {'status': 'NOT_FOUND', 'task_id': task_id, 'message': f'生图任务不存在（task_id={task_id}）'}
    response.raise_for_status()
    return response.json()

async def upload_image_for_apimart(client, provider, ref_url: str) -> str:
    """把本地图片转成上游可接受的输入。
    按 APIMart 文档上传到 /v1/uploads/images，拿到可用于生成接口的 http/https URL。
    绝不把 /output/* 或 /assets/* 这类本地路径直接传给上游。
    返回上游可用 URL；返回值以 "ERR:" 开头表示具体失败原因（供前端展示）。"""
    ref_url = str(ref_url or '').strip()
    if not ref_url:
        return 'ERR:空地址'
    if ref_url.startswith('http://') or ref_url.startswith('https://') or ref_url.startswith('asset://'):
        return ref_url
    base_url = _svc.video_api_root(provider)
    upload_url = f'{base_url}/v1/uploads/images'
    if ref_url.startswith('data:'):
        try:
            if ';base64,' not in ref_url:
                return 'ERR:不支持的 data URL（缺少 base64 段）'
            header, encoded = ref_url.split(';base64,', 1)
            mime = header.split(':', 1)[1].split(';', 1)[0] if ':' in header else 'image/png'
            raw = base64.b64decode(encoded)
            filename, content, ct = apimart_upload_payload_from_bytes(raw, mime, name_hint='canvas_image')
            resp = await apimart_upload_post(client, upload_url, _svc._main('api_headers')(json_body=False, provider=provider), (filename, content, ct), timeout=60)
            if resp.status_code in (200, 201):
                rj = resp.json()
                url = extract_apimart_asset_url(rj)
                if valid_apimart_video_image_input(url):
                    return url
                logger.error(f'APIMart 上传 data URL 返回中未找到可用 asset/url: {str(rj)[:300]}')
                return 'ERR:APIMart 上传响应未包含可用 URL'
            logger.error(f'APIMart 上传 data URL 失败 ({resp.status_code}): {resp.text[:300]}')
            return f'ERR:APIMart 上传失败({resp.status_code})'
        except ValueError as e:
            return f'ERR:{e}'
        except Exception as e:
            logger.error(f'APIMart 上传 data URL 异常: {e}')
            return f'ERR:上传异常 {e}'
    path = _svc.local_media_adapter_path(ref_url, 'image')
    if path:
        try:
            filename, content, ct = apimart_upload_file_payload(path)
            resp = await apimart_upload_post(client, upload_url, _svc._main('api_headers')(json_body=False, provider=provider), (filename, content, ct), timeout=60)
            if resp.status_code in (200, 201):
                rj = resp.json()
                url = extract_apimart_asset_url(rj)
                if valid_apimart_video_image_input(url):
                    return url
                logger.error(f'APIMart 文件上传返回中未找到可用 asset/url: {str(rj)[:300]}')
                return 'ERR:APIMart 上传响应未包含可用 URL'
            logger.error(f'APIMart 文件上传失败 ({resp.status_code}): {resp.text[:300]}')
            return f'ERR:APIMart 上传失败({resp.status_code})'
        except ValueError as e:
            return f'ERR:{e}'
        except Exception as e:
            logger.error(f'APIMart 文件上传异常: {e}')
            return f'ERR:上传异常 {e}'
    return 'ERR:不支持的图片来源（仅支持 http/https/asset/data 或应用本地媒体）'

async def upload_video_for_apimart(client, provider, ref_url: str) -> str:
    """尽力把本地参考视频转换为 APIMart 可接受的 http/https 或 asset:// URL。
    文档只公开了图片上传；如果视频上传端点不可用，会回退到 PUBLIC_BASE_URL 方案。"""
    ref_url = str(ref_url or '').strip()
    if not ref_url:
        return 'ERR:空地址'
    if valid_apimart_video_image_input(ref_url):
        return ref_url
    public_url = _svc.local_asset_public_url(ref_url)
    if public_url:
        return public_url
    path = _svc.local_media_adapter_path(ref_url, 'video')
    if not path:
        return f'ERR:{_svc.apimart_video_reference_error(ref_url)}'
    if not ref_url.startswith(f'{PROJECT_MEDIA_ADAPTER_SCHEME}://') and str(os.getenv('APIMART_TRY_VIDEO_UPLOAD') or '').strip().lower() not in {'1', 'true', 'yes', 'on'}:
        return f'ERR:{_svc.apimart_video_reference_error(ref_url)}'
    base_url = _svc.video_api_root(provider)
    filename, content, content_type = apimart_upload_raw_file_payload(path)
    upload_paths = ('/v1/uploads/videos', '/v1/uploads/files', '/v1/uploads/images')
    last_error = ''
    for upload_path in upload_paths:
        upload_url = f'{base_url}{upload_path}'
        try:
            files = {'file': (filename, content, content_type)}
            resp = await client.post(upload_url, headers=_svc._main('api_headers')(json_body=False, provider=provider), files=files, timeout=180)
            if resp.status_code in (200, 201):
                rj = resp.json()
                url = extract_apimart_asset_url(rj)
                if valid_apimart_video_image_input(url):
                    return url
                last_error = '上传响应未包含可用 URL'
                logger.error(f'APIMart 视频上传返回中未找到可用 asset/url ({upload_path}): {str(rj)[:300]}')
                continue
            last_error = f'{upload_path} 返回 {resp.status_code}: {resp.text[:200]}'
            logger.error(f'APIMart 视频上传失败 {last_error}')
        except Exception as e:
            last_error = f'{upload_path} 异常：{e}'
            logger.error(f'APIMart 视频上传异常: {last_error}')
    return f'ERR:APIMart 未提供可用的视频文件上传入口（{last_error}）。请配置 PUBLIC_BASE_URL，或使用公网 http/https / asset:// 视频地址。'

async def upload_audio_for_apimart(client, provider, ref_url: str) -> str:
    """把本地参考音频转换为 APIMart 可接受的 http/https 或 asset:// URL。
    优先用公网地址（PUBLIC_BASE_URL），否则尝试上传到 APIMart 文件端点。
    返回值以 "ERR:" 开头表示失败原因。"""
    ref_url = str(ref_url or '').strip()
    if not ref_url:
        return 'ERR:空地址'
    if valid_apimart_video_image_input(ref_url):
        return ref_url
    public_url = _svc.local_asset_public_url(ref_url)
    if public_url:
        return public_url
    base_url = _svc.video_api_root(provider)
    upload_paths = ('/v1/uploads/audios', '/v1/uploads/files', '/v1/uploads/images')
    last_error = ''
    if ref_url.startswith('data:'):
        if ';base64,' not in ref_url:
            return 'ERR:不支持的 data URL（缺少 base64 段）'
        header, encoded = ref_url.split(';base64,', 1)
        mime = header.split(':', 1)[1].split(';', 1)[0] if ':' in header else 'audio/mpeg'
        try:
            raw = base64.b64decode(encoded)
        except Exception as exc:
            return f'ERR:音频 data URL 解码失败：{exc}'
        ext = mimetypes.guess_extension(mime) or '.mp3'
        filename, content, content_type = (f'canvas_audio{ext}', raw, mime or 'audio/mpeg')
    else:
        path = _svc.local_media_adapter_path(ref_url, 'audio')
        if not path:
            return f'ERR:{_svc.apimart_video_reference_error(ref_url)}'
        filename, content, content_type = apimart_upload_raw_file_payload(path)
    for upload_path in upload_paths:
        upload_url = f'{base_url}{upload_path}'
        try:
            files = {'file': (filename, content, content_type)}
            resp = await client.post(upload_url, headers=_svc._main('api_headers')(json_body=False, provider=provider), files=files, timeout=180)
            if resp.status_code in (200, 201):
                rj = resp.json()
                url = extract_apimart_asset_url(rj)
                if valid_apimart_video_image_input(url):
                    return url
                last_error = '上传响应未包含可用 URL'
                continue
            last_error = f'{upload_path} 返回 {resp.status_code}: {resp.text[:200]}'
        except Exception as exc:
            last_error = f'{upload_path} 异常：{exc}'
    return f'ERR:APIMart 未提供可用的音频文件上传入口（{last_error}）。请配置 PUBLIC_BASE_URL，或使用公网 http/https / asset:// 音频地址。'

async def submit_apimart_avatar_asset(provider, public_url: str, name: str, kind: str, project_name: str='default', group_name: str='') -> str:
    """把一个公网可访问的素材提交到 APIMart private-avatar 审核，立即返回任务 ID（不阻塞轮询）。"""
    base_url = _svc.video_api_root(provider)
    if not base_url:
        raise HTTPException(status_code=400, detail=f"{provider.get('name') or provider['id']} 未配置 Base URL")
    register_url = f'{base_url}/v1/seedance2/private-avatar'
    body = {'project_name': str(project_name or 'default').strip() or 'default', 'asset_type': apimart_avatar_asset_type(kind), 'group': {'name': (group_name or name or '数字人素材')[:60]}, 'assets': [{'url': public_url, 'name': (name or 'asset')[:60]}]}
    async with _create_upstream_async_client(register_url, direct=load_upstream_direct(), timeout=120) as client:
        resp = await client.post(register_url, headers=_svc._main('api_headers')(provider=provider), json=body, timeout=120)
        if resp.status_code not in (200, 201):
            raise HTTPException(status_code=502, detail=f'APIMart 数字人注册失败（{resp.status_code}）：{resp.text[:300]}')
        data = resp.json()
        task = data.get('data') if isinstance(data.get('data'), dict) else data
        task_id = str(task.get('id') or task.get('task_id') or '').strip()
        if not task_id:
            raise HTTPException(status_code=502, detail=f'APIMart 数字人注册返回中未找到任务 ID：{str(data)[:300]}')
        return task_id

async def check_apimart_avatar_task(provider, task_id: str) -> Dict[str, Any]:
    """查询一次 APIMart 审核任务。返回 {status: Active/Processing/Failed, asset_uri, detail}。"""
    base_url = _svc.video_api_root(provider)
    if not base_url:
        raise HTTPException(status_code=400, detail=f"{provider.get('name') or provider['id']} 未配置 Base URL")
    task_url = f'{base_url}/v1/tasks/{task_id}'
    async with _create_upstream_async_client(task_url, direct=load_upstream_direct(), timeout=60) as client:
        resp = await client.get(task_url, headers=_svc._main('api_headers')(provider=provider), timeout=60)
        if resp.status_code not in (200, 201):
            raise HTTPException(status_code=502, detail=f'查询审核状态失败（{resp.status_code}）：{resp.text[:200]}')
        payload = resp.json()
    node = payload.get('data') if isinstance(payload.get('data'), dict) else payload
    status = str(node.get('status') or '').strip().lower()
    if status in AVATAR_TASK_DONE_STATUSES:
        asset_uri = extract_apimart_avatar_asset_uri(payload)
        if not asset_uri:
            return {'status': 'Failed', 'asset_uri': '', 'detail': '审核完成，但未返回可用的 asset:// 地址（可能部分素材被拒）。'}
        return {'status': 'Active', 'asset_uri': asset_uri, 'detail': ''}
    if status in AVATAR_TASK_FAIL_STATUSES:
        return {'status': 'Failed', 'asset_uri': '', 'detail': f'审核未通过（{status}）。'}
    return {'status': 'Processing', 'asset_uri': '', 'detail': '审核中'}

async def save_ai_image_to_output(image_data, prefix='online_', category='output'):
    def discard_unpublished(file: Path) -> None:
        try:
            file.unlink(missing_ok=True)
        except OSError as exc:
            # 清理失败不能把取消变成普通的生成失败。
            logger.warning('删除未交付的图片文件失败：%s', exc)

    filename = f'{prefix}{uuid.uuid4().hex[:10]}.png'
    path = _svc.output_path_for(filename, category)
    if image_data['type'] == 'b64':
        mime_type = str(image_data.get('mime_type') or '').lower()
        if 'jpeg' in mime_type or 'jpg' in mime_type:
            filename = filename[:-4] + '.jpg'
            path = _svc.output_path_for(filename, category)
        elif 'webp' in mime_type:
            filename = filename[:-4] + '.webp'
            path = _svc.output_path_for(filename, category)
        started = time.perf_counter()
        content = await asyncio.to_thread(base64.b64decode, image_data['value'])
        _record_current_image_decode('base64', (time.perf_counter() - started) * 1000, len(content))
        started = time.perf_counter()
        await asyncio.to_thread(validate_generated_image, BytesIO(content))
        _record_current_image_decode('image', (time.perf_counter() - started) * 1000, len(content))

        def write():
            with open(path, 'wb') as f:
                f.write(content)

        try:
            # #735：写失败或被取消，这个文件都还没交给调用方，要删掉。取消时得等线程写完再删：
            # 不等的话可能删在建文件之前，留下没人引用的文件；Windows 上也删不掉线程还开着的文件。
            await run_blocking_to_completion(write)
        except BaseException:
            discard_unpublished(Path(path))
            raise
        return _svc.output_url_for(filename, category)
    value = image_data['value']
    if value.startswith('/output/') or value.startswith('/assets/'):
        return value
    value = rewrite_runninghub_file_url(value)
    timeout = httpx.Timeout(connect=20.0, read=300.0, write=60.0, pool=20.0)
    descriptor, temporary_name = tempfile.mkstemp(prefix='firefly-image-', suffix='.tmp', dir=os.path.dirname(path))
    os.close(descriptor)
    temporary_path = Path(temporary_name)
    try:
        # Reuse public-DNS/IP pinning at every redirect; a URL is not an archived result.
        await _download_generation_asset(value, temporary_path, timeout,
                                         **({'https_only': True} if image_data.get('https_only') else {}))
        started = time.perf_counter()
        # #735：finally 会删这个临时文件。取消时要等线程放开文件再走到那里，Windows 删不掉打开着的文件。
        _width, _height, mime_type = await run_blocking_to_completion(validate_generated_image, temporary_path)
        _record_current_image_decode('image', (time.perf_counter() - started) * 1000, temporary_path.stat().st_size)
        suffix = '.jpg' if mime_type == 'image/jpeg' else '.webp' if mime_type == 'image/webp' else '.gif' if mime_type == 'image/gif' else '.png'
        filename = filename[:-4] + suffix
        path = _svc.output_path_for(filename, category)
        os.replace(temporary_path, path)
        return _svc.output_url_for(filename, category)
    finally:
        discard_unpublished(temporary_path)

async def save_remote_video_to_output(url, prefix='video_', category='output'):
    if not url:
        return ''
    if url.startswith('/output/') or url.startswith('/assets/'):
        return url
    video_exts = {'.mp4', '.webm', '.mov', '.m4v', '.avi', '.mkv', '.flv'}
    parsed = urllib.parse.urlparse(str(url or '').strip())
    if parsed.scheme not in ('http', 'https') or not parsed.netloc:
        return url
    clean_ext = os.path.splitext(parsed.path)[1].lower()
    stem = f'{prefix}{uuid.uuid4().hex[:10]}'
    filename = f"{stem}{(clean_ext if clean_ext in video_exts else '.mp4')}"
    path = _svc.output_path_for(filename, category)
    try:
        timeout = httpx.Timeout(connect=20.0, read=VIDEO_POLL_TIMEOUT, write=60.0, pool=20.0)
        headers = {'User-Agent': 'Firefly-Canvas/1.0', 'Accept': 'video/*,application/octet-stream,*/*;q=0.8'}
        from app.services.image_transport import shared_tls_context
        async with _create_upstream_async_client(url, direct=load_upstream_direct(), timeout=timeout, follow_redirects=True, headers=headers, verify=await shared_tls_context()) as client:
            response = await client.get(url)
            response.raise_for_status()
            content_type = (response.headers.get('Content-Type') or '').lower()
            if 'text/html' in content_type or 'application/json' in content_type:
                raise RuntimeError(f'unexpected video content type: {content_type}')
            ext = clean_ext
            if ext in video_exts:
                filename = f'{stem}{ext}'
                path = _svc.output_path_for(filename, category)
            elif 'webm' in content_type:
                filename = f'{stem}.webm'
                path = _svc.output_path_for(filename, category)
            elif 'quicktime' in content_type or 'mov' in content_type:
                filename = f'{stem}.mov'
                path = _svc.output_path_for(filename, category)
            elif 'x-matroska' in content_type or 'mkv' in content_type:
                filename = f'{stem}.mkv'
                path = _svc.output_path_for(filename, category)
            elif 'x-flv' in content_type or 'flv' in content_type:
                filename = f'{stem}.flv'
                path = _svc.output_path_for(filename, category)
            with open(path, 'wb') as f:
                f.write(response.content)
            if os.path.getsize(path) <= 0:
                raise RuntimeError('empty video response')
            return _svc.output_url_for(filename, category)
    except Exception as e:
        logger.warning(f'保存上游视频失败: {e}')
        try:
            if os.path.exists(path):
                os.remove(path)
        except Exception:
            pass
        return url

def _gemini_generation_reference_part(r) -> dict:
    # #493：gemini native 参考图 part 构造接缝（契约测试 patch 此符号）：
    # 远程 URL 维持 main 的 fileData.fileUri 一等公民透传；本地用预算后的发送副本。
    if r.passthrough:
        return {'fileData': {'fileUri': r.passthrough_value}}
    return {'inlineData': {'mimeType': r.current_mime, 'data': base64.b64encode(r.current_raw()).decode('ascii')}}

# #591: Soon 标准分辨率参考图走原 multipart，不带格式字段；下表只用于 generateContent。
_NATIVE_NB3_OUTPUT_FORMATS = {
    'jpeg': (None, None),
    'png': ('IMAGE_PNG', 'image/png'),
    # Gemini ImageResponseFormat documents only JPEG and PNG (#705); don't send an unknown enum.
    'webp': (None, 'image/webp'),
}


def _native_nb3_requested_format(image_parameters):
    parameters = image_parameters if isinstance(image_parameters, dict) else {}
    value = str(parameters.get('output_format') or '').strip().casefold()
    return value if value in _NATIVE_NB3_OUTPUT_FORMATS else 'jpeg'


def _with_soon_reference_nb3_format(image, model, image_parameters, soon_reference_edit):
    if soon_reference_edit and str(model or '').strip().casefold() == GEMINI_NATIVE_NB3_MODEL:
        return {**image, 'requested_format': _native_nb3_requested_format(image_parameters)}
    return image


def _require_action_source(references, action):
    if len(references or ()) != 1:
        raise HTTPException(status_code=400, detail=f'{action}只允许一张源图，不能附加其他参考图。')
    source = references[0]
    role = source.get('role') if isinstance(source, Mapping) else getattr(source, 'role', '')
    if str(role or '').strip().casefold() == 'mask':
        raise HTTPException(status_code=400, detail=f'{action}不能使用蒙版。')


def _require_image_action(action, parameters, references, provider, model, *, runware=False):
    label = {'matting': '抠出物体', 'layer_split': '图层拆分', 'upscale': 'AI 放大', 'svg_layering': '分层 SVG'}[action]
    # 传输层拿到的是合并了尺寸和输出格式的字典，动作约束仍以项目入口的定义为准。
    try:
        options = ProjectImageParameters.model_validate(
            {key: parameters[key] for key in ProjectImageParameters.model_fields if key in parameters}, strict=True)
    except ValueError:
        raise HTTPException(status_code=400, detail=f'请检查{label}的参数，不能同时执行其他图片操作。') from None
    if action == 'matting':
        mode = 'single' if len(options.matting.objects) == 1 else 'multi'
        if (mode == 'single') != runware or soon_matting_mode(provider, model) != mode:
            raise HTTPException(status_code=400, detail='抠出物体只支持 soon 的 Nano Banana 3，单个物体用 Runware，多个物体用原生接口。')
    elif not is_soon_native_layer_split_route(provider, model):
        raise HTTPException(status_code=400, detail=f'{label}只支持 soon 原生 Nano Banana 3。')
    _require_action_source(references, label)
    if action != 'layer_split' and not callable(IMAGE_POLL_RECEIPT.get()):
        raise HTTPException(status_code=400, detail=f'{label}需要使用支持回执恢复的项目生图入口。')
    return getattr(options, action)


_UPSCALE_OVER_LIMIT = 'AI 放大请求超过本地上传限制，请换用较小的原图。'


def _upscale_source_part(reference, target, known_limit):
    from app.services.image_actions import inspect_upscale_source
    # #681：放大输入不是可压缩的参考图；以将发送的原始字节为准，不依赖扩展名和系统 MIME 表。
    value = _generation_reference_value(reference)
    path = _svc._main('local_media_adapter_path')(value, 'image')
    # 单是 Base64 就会超限时不读完整文件、不解码大图；临界值仍由序列化后的请求判定。
    max_raw = known_limit.local_bytes // 4 * 3 if known_limit else None
    try:
        if path:
            with open(path, 'rb') as stream:
                raw = stream.read(max_raw + 1 if max_raw is not None else -1)
        elif value.startswith('data:image/') and ';base64,' in value:
            raw = base64.b64decode(value.split(';base64,', 1)[1], validate=True)
        else:
            raise ValueError
        if max_raw is not None and len(raw) > max_raw:
            raise HTTPException(status_code=413, detail=_UPSCALE_OVER_LIMIT)
        plan, mime = inspect_upscale_source(BytesIO(raw), target)
        if plan != (target,):
            raise HTTPException(status_code=400, detail='原图尺寸不足以直接放大到 8K，请先放大到 2K。')
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=400, detail='请检查 AI 放大原图尺寸并使用静态 PNG、JPEG 或 WebP 图片。') from exc
    return {'inlineData': {'mimeType': mime, 'data': base64.b64encode(raw).decode('ascii')}}


def _native_action_transport(provider, endpoint, *, verify, **options):
    from app.services import soon_native_recovery
    if not soon_native_recovery.is_soon_native_endpoint(endpoint):
        raise HTTPException(status_code=400, detail='该操作只支持 soon 原生 Nano Banana 3。')
    # #721 / #681：一次授权只允许一次 POST，哪怕传输层能证明请求体未写完也不能重发。
    return _create_image_transport_client(provider, target_url=endpoint, max_upload_retries=0, verify=verify, **options)


async def generate_gemini_provider_image(prompt, size, model, reference_images=None, provider=None, image_parameters=None,
                                         progress_callback=None):
    from firefly_generation import requested_image_action
    action = requested_image_action(image_parameters)
    if action:
        action_options = _require_image_action(action, image_parameters, reference_images, provider, model)
    elif any(is_explicit_image_mask(ref) for ref in reference_images or []):
        raise HTTPException(status_code=400, detail=MASK_NEEDS_RUNWARE)
    model_name = gemini_model_name(soon_gemini_native_model(provider, model))
    endpoint = _svc.gemini_endpoint_url(provider, model_name)
    if (spec_limit := _spec_reference_limit(model)) is not None:
        _require_image_reference_limit(reference_images or [], spec_limit)
    known_limit = _lookup_known_body_limit(endpoint)
    requested_format = None
    if action == 'upscale':
        target = action_options.target
        # #681：提示词仅供本地展示，Google UPSCALE 不接受文字和比例，也不能套用普通生图的默认格式。
        first_part = await run_blocking_to_completion(_upscale_source_part, reference_images[0], target, known_limit)
        prepared_refs = []
        image_config = {'task': 'UPSCALE', 'imageSize': target.upper()}
        generation_config = {'responseModalities': ['IMAGE'], 'imageConfig': image_config}
    else:
        first_part = {'text': prompt.strip()}
        prepared_refs = _budgeted_prepared_references((reference_images or [])[:ONLINE_IMAGE_REFERENCE_MAX])
        image_config = gemini_image_config(size, image_parameters, model=model_name)
        generation_config = {'responseModalities': ['TEXT', 'IMAGE'], 'imageConfig': image_config}
        if action:
            # #721 / #681：拆层、透明抠图和 SVG+PNG 配对都不能套用普通生图的统一输出格式。
            image_config['imageSize'] = '2K'
            if action == 'matting':
                image_config['background'] = 'TRANSPARENT'
            elif action == 'svg_layering':
                image_config['task'] = 'SVG_LAYERING'
            generation_config['thinkingConfig'] = {'thinkingLevel': 'MEDIUM' if action == 'svg_layering' else 'HIGH'}
        elif model_name.casefold() == GEMINI_NATIVE_NB3_MODEL:
            requested_format = _native_nb3_requested_format(image_parameters)
            gemini_mime, vertex_mime = _NATIVE_NB3_OUTPUT_FORMATS[requested_format]
            if vertex_mime:
                generation_config['imageConfig'] = {**image_config, 'imageOutputOptions': {'mimeType': vertex_mime}}
            if gemini_mime:
                generation_config['responseFormat'] = {'image': {'mimeType': gemini_mime}}

    def build_gemini_request(refs_list):
        parts = [first_part, *(_gemini_generation_reference_part(r) for r in refs_list)]
        body = {'contents': [{'role': 'user', 'parts': parts}], 'generationConfig': generation_config}
        request = client.build_request('POST', endpoint, headers=_svc._main('api_headers')(provider=provider), json=body)
        if action == 'upscale' and known_limit and len(request.content) > known_limit.local_bytes:
            raise HTTPException(status_code=413, detail=_UPSCALE_OVER_LIMIT)
        return request

    from app.services.image_transport import shared_tls_context
    from app.services import soon_native_recovery
    soon_native = soon_native_recovery.is_soon_native_endpoint(endpoint)
    recover_after = None
    options = dict(client_factory=httpx.AsyncClient, phase_tag='generate',
                   timeout=httpx.Timeout(connect=20.0, read=1800.0, write=120.0, pool=20.0),
                   direct=load_upstream_direct())
    verify = await shared_tls_context()
    transport = (_native_action_transport(provider, endpoint, verify=verify, **options) if action else
                 _create_image_transport_client(provider, target_url=endpoint, max_upload_retries=2, verify=verify, **options))
    async with transport as client:
        # #720: soon 网关截断后只能凭客户端任务号取回；没有回执入口时只带头，不取回。
        submit = (soon_native_recovery.NativeSubmit(client, provider, model, progress_callback=progress_callback,
                                                    native_progress=bool(action) or requested_format is not None)
                  if soon_native else None)

        async def send_native(request):
            if submit is not None:
                return await submit.send(request)
            if requested_format is None or progress_callback is None:
                return await client.send(request)
            # 非 Soon 也要等请求体写完再结束上传，但不接入 Soon 的回执、取回或超时逻辑。
            inner = request.extensions.get('trace')

            async def trace(name, info):
                if name.endswith('.send_request_body.complete'):
                    progress_callback('provider_generating', native_response=True)
                if inner is not None:
                    await inner(name, info)

            request.extensions['trace'] = trace
            response = await client.send(request, stream=True)
            return await soon_native_recovery.read_native_response(response, progress_callback)

        try:
            response, _sent_request = await _budgeted_json_send(
                client, build_gemini_request, prepared_refs, known_limit,
                send_request=send_native, allow_resubmit=not action)
            if submit is not None and submit.retrievable(response=response):
                recover_after = f'HTTP {response.status_code}'
            else:
                response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            if AGENT_IMAGE_ATTEMPT.get():
                raise response_failure(response) from exc
            raise
        except httpx.HTTPError as exc:
            if submit is not None and submit.retrievable(error=exc):
                stalled = isinstance(exc, soon_native_recovery.SoonResponseStalled)
                recover_after = f'{type(exc).__name__} ({exc})' if stalled else type(exc).__name__
            elif submit is not None and isinstance(exc, soon_native_recovery.SoonResponseStalled):
                # 这个异常只在请求体可能已整包送达后才抛，上游可能已经在生成；没有回执取不回，不能说成可重试。
                raise soon_native_recovery.stalled_without_receipt(submit.task_id) from exc
            elif AGENT_IMAGE_ATTEMPT.get():
                raise UpstreamImageFailure('图片提交结果无法确认，请先核对服务商任务与用量', uncertain=True) from exc
            else:
                raise
        if recover_after is None:
            raw = _image_response_json(response)
            try:
                image = _extract_generation_image(raw, response)
            except HTTPException as exc:
                if submit is not None:
                    # 200 但没有图是确定结论，按任务号也取不到图。
                    await submit.withdraw()
                raise GeminiImageMissing(_gemini_no_image_detail(raw, prompt, provider, _sent_request.headers)) from exc
    if recover_after is not None:
        # 只发 GET；生成请求绝不重发（重发会再扣一次费）。
        raw = await submit.recover(recover_after, progress_callback)
        image = {**extract_images(raw)[0], 'recovered_via': soon_native_recovery.RECOVERED_VIA}
    # Keep wire parameters separate from provider-controlled response data (ADR 0006).
    result = {**image, 'gemini_image_config': image_config}
    if requested_format is not None:
        result['requested_format'] = requested_format
    return result, raw


def _gemini_no_image_detail(raw, prompt, provider, headers):
    candidates = raw.get('candidates') if isinstance(raw, dict) else None
    reasons, excerpts = [], []
    remaining = 500
    for candidate in candidates if isinstance(candidates, list) else ():
        reason = candidate.get('finishReason') if isinstance(candidate, dict) else None
        if isinstance(reason, str) and re.fullmatch(r'[A-Z][A-Z0-9_]{0,63}', reason) and reason not in reasons and len(reasons) < 3:
            reasons.append(reason)
        for part in gemini_image_candidate_parts(candidate):
            text = part.get('text')
            if remaining and isinstance(text, str) and part.get('thought') is not True:
                piece = text.lstrip()[:remaining].strip()
                if piece:
                    excerpts.append(piece)
                    remaining = max(0, remaining - len(piece) - 1)
    secret_headers = [value for key, value in headers.items()
                      if re.search(r'authorization|secret|key|token|cookie|signature', key, re.I)]
    excerpt = redact_failure_detail(' '.join(excerpts), sensitive=(prompt, *sensitive_provider_values(provider),
        *secret_headers, *(value.split(' ', 1)[-1] for value in secret_headers)))[:200]
    return f"生图接口没有返回图片数据（finishReason: {', '.join(reasons) or 'unknown'}）{f'；响应文本：{excerpt}' if excerpt else ''}"


def _extract_generation_image(raw, response):
    started = time.perf_counter()
    image = extract_image(raw)
    value = image.get('value') if isinstance(image, dict) else None
    if isinstance(value, str):
        _record_image_decode(response, 'extract', (time.perf_counter() - started) * 1000, len(value.encode('utf-8')))
    return image


async def generate_volcengine_provider_image(prompt, size, model, reference_images=None, provider=None, preserve_size=False, image_parameters=None):
    endpoint = _svc.volcengine_endpoint_url(provider)
    size = normalize_volcengine_size(size, model, preserve_size=preserve_size, image_parameters=image_parameters)
    body = {'model': model, 'prompt': prompt, 'size': size, 'response_format': 'url'}
    images = [_svc.volcengine_image_payload(ref) for ref in (reference_images or [])[:ONLINE_IMAGE_REFERENCE_MAX]]
    images = [value for value in images if value]
    if images:
        body['image'] = images
    from app.services.image_transport import shared_tls_context
    async with _create_image_transport_client(provider, client_factory=httpx.AsyncClient, phase_tag='generate', max_upload_retries=2, timeout=httpx.Timeout(connect=20.0, read=1800.0, write=120.0, pool=20.0), target_url=endpoint, direct=load_upstream_direct(), verify=await shared_tls_context()) as client:
        response = await client.post(endpoint, headers=_svc._main('api_headers')(provider=provider), json=body)
        response.raise_for_status()
        raw = response.json()
        return (extract_image(raw), raw)

# #330: MiniMax H3 Image（国内站 api.minimax.cn，独立协议 'minimax'）。
# 该接口非幂等：请求发出后即使客户端超时/断连，上游仍会完成生成并计费（按 n 张计）。
# 因此本协议不得套任何自动重试/重发封装（httpx_request_with_transient_retries、
# run_provider_generation_with_backoff 的 429 退避均不得作用于此路径）：
# 失败/超时/429 一律只报错，文案提示「重发前先看用量，避免重复扣费」。
MINIMAX_REFERENCE_MAX = 16
# 服务端最长等 600 秒——客户端 read 超时不得低于该上限（默认跟随 REQUEST_TIMEOUT，下限 600s）。
MINIMAX_IMAGE_READ_TIMEOUT = max(float(AI_REQUEST_TIMEOUT), 600.0)
# 错误码表（国内站实测 + 文档）：401/402/429 语义必须分开，不能共用一句「限流/余额」。
MINIMAX_HTTP_ERROR_MESSAGES = {
    (401, '2049'): 'MiniMax API Key 无效。请检查 Key 是否正确；注意 MiniMax 国内站与国际站账号体系独立，Key 不通用。',
    (402, '1008'): 'MiniMax 账号余额不足，请充值后再试。',
    (402, '2053'): 'MiniMax 账号 credit 余额不足，请充值或开启自动扣 credit。',
    (402, '2067'): 'MiniMax 账号已到达用量上限且未开启自动扣 credit，请提高用量上限或为账号开启自动扣 credit。',
    (402, '2068'): '当前 MiniMax 订阅档位不含该模型，请切换到包含该模型的档位，或改用按量计费。',
    (429, '1002'): 'MiniMax 按每分钟请求数限流（每次请求按 n 张计）。请等待片刻再试；本请求未自动重发，避免重复扣费。',
    (429, '2056'): '当前 MiniMax M Plan 订阅已到达用量上限，请在下个计费周期再试。',
    (500, '1000'): 'MiniMax 服务端内部错误，请稍后重试。',
}
# 国内站实测错误体为 {"error": {"type", "message": "insufficient balance (1008)", "http_code"}}，
# 业务码只出现在 message 末尾括号里。
_MINIMAX_MESSAGE_CODE_RE = re.compile(r'\((\d{3,5})\)\s*$')
_MINIMAX_ASPECT_RE = re.compile(r'^(\d+(?:\.\d+)?):(\d+(?:\.\d+)?)$')
_MINIMAX_ASPECT_MAX_TERM = 300
_MINIMAX_ASPECT_MIN = Fraction(1, 3)
_MINIMAX_ASPECT_MAX = Fraction(3, 1)
_MINIMAX_AREAS = {'1K', '2K', '4K'}
_MINIMAX_OUTPUT_FORMATS = {'png', 'jpeg', 'jpg', 'webp'}

def _minimax_aspect_ratio(value):
    """把任意比例换成 H3 接受的 X:Y（X、Y 为 1–300 整数，比值在 1:3–3:1 之间）。

    画布「原图比例」会算出 1920:1081 这类值，维护者定为自动取最接近的比例：
    超出 1:3–3:1 先钳到边界，再在 Y∈1..300 里找误差最小的 X:Y（同误差取最小 Y，即最简形式）。
    本身合法的值原样返回。缺失/不可解析返回 None（退回纯 auto）。
    """
    text = str(value or '').strip()
    if not text:
        return None
    match = _MINIMAX_ASPECT_RE.match(text)
    if not match:
        logger.warning(f'MiniMax 比例不可解析，忽略：{text}')
        return None
    width, height = Fraction(match.group(1)), Fraction(match.group(2))
    if not width or not height:
        logger.warning(f'MiniMax 比例不可解析，忽略：{text}')
        return None
    target = min(max(width / height, _MINIMAX_ASPECT_MIN), _MINIMAX_ASPECT_MAX)
    if target == width / height and width.denominator == height.denominator == 1 and max(width, height) <= _MINIMAX_ASPECT_MAX_TERM:
        return text
    best = None
    for y in range(1, _MINIMAX_ASPECT_MAX_TERM + 1):
        x = min(_MINIMAX_ASPECT_MAX_TERM, max(1, round(target * y)))
        if not (_MINIMAX_ASPECT_MIN <= Fraction(x, y) <= _MINIMAX_ASPECT_MAX):
            continue
        error = abs(Fraction(x, y) - target)
        if best is None or error < best[0]:
            best = (error, x, y)
    snapped = f'{best[1]}:{best[2]}'
    logger.info(f'MiniMax 比例 {text} 近似为 {snapped}')
    return snapped

def _minimax_area(value):
    """画布档位 1k/2k/4k → H3 的 area；未知值回落 4K（H3 缺省档）。"""
    text = str(value or '').strip().upper()
    return text if text in _MINIMAX_AREAS else '4K'

def _minimax_output_format(value):
    text = str(value or '').strip().lower()
    return text if text in _MINIMAX_OUTPUT_FORMATS else 'png'

def _minimax_check_reference(provider_name, index, image_url):
    """官方参考图限制：宽高 [128, 8192] px、长短边比 ≤4:1。越界上游会 400，本地先拦并指明是哪张。

    只检查 data URI（画布本地图）；公网 URL 原样透传，由上游校验。
    """
    if not image_url.startswith('data:'):
        return
    try:
        with Image.open(BytesIO(base64.b64decode(image_url.split(',', 1)[1]))) as img:
            width, height = img.size
    except Exception:
        return
    if min(width, height) < 128 or max(width, height) > 8192 or max(width, height) > 4 * min(width, height):
        raise HTTPException(status_code=400, detail=f'{provider_name} 第 {index} 张参考图尺寸 {width}x{height} 不符合平台限制（宽高 128–8192 px、长短边比 ≤4:1），请裁剪或更换参考图')

def _minimax_upstream_error(response):
    """从 MiniMax 错误响应提取 (code, message)，兼容顶层 code / base_resp / error 对象三种形态。"""
    try:
        body = response.json()
    except Exception:
        return ('', '')
    if not isinstance(body, dict):
        return ('', '')
    base_resp = body.get('base_resp') if isinstance(body.get('base_resp'), dict) else {}
    error = body.get('error') if isinstance(body.get('error'), dict) else {}
    code = ''
    for candidate in (body.get('code'), base_resp.get('status_code'), error.get('code'), body.get('status_code')):
        if candidate not in (None, ''):
            code = str(candidate)
            break
    message = ''
    for candidate in (body.get('message'), base_resp.get('status_msg'), error.get('message'), error.get('msg'), body.get('msg')):
        if candidate not in (None, ''):
            message = str(candidate)
            break
    if not code:
        match = _MINIMAX_MESSAGE_CODE_RE.search(message)
        if match:
            code = match.group(1)
    return (code, message)

def _minimax_http_error_detail(provider_name, response):
    status = int(getattr(response, 'status_code', 0) or 0)
    code, message = _minimax_upstream_error(response)
    text = MINIMAX_HTTP_ERROR_MESSAGES.get((status, code))
    if text:
        detail = f'{provider_name}：{text}'
        if code:
            detail = f'{detail}（code {code}）'
    elif status == 422:
        # 官方文档：全部生成项都未过内容安全时整体返回 422。
        detail = f'{provider_name} 内容安全：生成图全部未通过平台内容审核（422），请调整提示词或参考图后重试'
    elif status == 400:
        detail = f'{provider_name} 参数校验失败（{status}），请检查提示词长度、比例/档位，以及参考图尺寸（宽高 128–8192 px、长短边比 ≤4:1）'
    else:
        detail = f'{provider_name} 图片接口错误（HTTP {status}，code {code or "未知"}）'
    if message and message not in detail:
        detail = f'{detail}（上游：{message[:200]}）'
    return detail

def _minimax_item_error(provider_name, error):
    """data[].error 失败项人话化；1027 = 输出图未过内容安全（只出现在 data[].error）。"""
    code = str(error.get('code') or '')
    message = str(error.get('message') or '')
    if code == '1027':
        return f'{provider_name} 内容安全：生成图未通过平台内容审核（1027: {message or "无说明"}），请调整提示词或参考图后重试'
    return f'{provider_name} 图片项失败（code {code or "未知"}: {message or "无说明"}）'

def _minimax_collect_result(provider_name, raw):
    """逐项解析 ImagesResponse，返回 (image_data, errors)。

    data 长度恒为 n，只要 1 张成功 HTTP 就是 200——不能只看状态码：
    成功项按其他协议惯例返回 {'type': 'url'/'b64', ...}，交给现有落盘流程
    （save_ai_image_to_output / output_path_for，产物即项目媒体原件）；
    失败项只带 error（如 1027 内容安全），汇总进人类可读错误列表。
    """
    items = raw.get('data') if isinstance(raw, dict) and isinstance(raw.get('data'), list) else []
    image_data = None
    errors = []
    for item in items:
        if not isinstance(item, dict):
            continue
        error = item.get('error')
        if isinstance(error, dict) and (error.get('code') not in (None, '') or error.get('message') not in (None, '')):
            errors.append(_minimax_item_error(provider_name, error))
            continue
        url = item.get('url')
        if isinstance(url, str) and url.strip():
            if image_data is None:
                image_data = {'type': 'url', 'value': url.strip()}
            continue
        b64 = item.get('b64_json')
        if isinstance(b64, str) and b64.strip():
            if image_data is None:
                output_format = str(raw.get('output_format') or '').strip().lower() if isinstance(raw, dict) else ''
                mime_type = {'jpeg': 'image/jpeg', 'jpg': 'image/jpeg', 'webp': 'image/webp'}.get(output_format, 'image/png')
                image_data = {'type': 'b64', 'value': b64.strip(), 'mime_type': mime_type}
    return (image_data, errors)

def _split_image_reference_roles(references):
    # Names are labels, not provenance. Project ID-only legacy mask checks belong to the project boundary.
    images, masks = [], []
    for ref in references or []:
        if is_explicit_image_mask(ref):
            masks.append(ref)
        else:
            if not _generation_reference_value(ref):
                _raise_unavailable_image_reference(len(images) + 1)
            images.append(ref)
    return images, masks


def _require_image_reference_limit(image_refs, limit):
    if len(image_refs) > limit:
        raise HTTPException(status_code=400, detail=f'当前接口最多接收 {limit} 张参考图（收到 {len(image_refs)} 张），请减少参考图后重试')


def _spec_reference_limit(model):
    # 只有 model_specs 显式声明上限的模型才硬拦（#695 NB3 = 14）；未声明的维持原有截断行为。
    limit = ((model_spec_for(model) or {}).get('limits') or {}).get('max_reference_images')
    return limit if type(limit) is int and limit >= 0 else None


def _raise_unavailable_image_reference(index):
    raise HTTPException(status_code=400, detail=f'第 {index} 张参考图无法读取或不能用于当前接口，请重新选择参考图')


async def generate_minimax_provider_image(prompt, size, model, reference_images=None, provider=None, image_parameters=None, progress_callback=None):
    """#330 MiniMax H3 Image：有参考图 → /images/edits（图生图），否则 → /images/generations（文生图）。

    请求体契约（已实测，不要改）：n 固定 1；size 固定 'auto'（aspect_ratio/area 只与 auto 生效，
    WxH 与二者同传直接 400）；不传 disable_prompt_enhanced（不传即提示词增强恒开）；不传 stream（不做 SSE）。
    图生图的增强结果在 data[].revised_prompt。超时 ≥600s、无自动重试（见文件头注释）。
    """
    params = image_parameters or {}
    provider_name = str((provider or {}).get('name') or (provider or {}).get('id') or 'MiniMax')
    image_refs, _ = _split_image_reference_roles(reference_images)
    _require_image_reference_limit(image_refs, MINIMAX_REFERENCE_MAX)
    use_edits = bool(image_refs)
    body = {
        'model': model,
        'prompt': str(prompt or '').strip(),
        'n': 1,
        **image_request_wire_spec(provider, model, size, '', params, minimax=True)['fields'],
        'response_format': 'url',
    }
    aspect_ratio = _minimax_aspect_ratio(params.get('aspect_ratio'))
    if aspect_ratio:
        body['aspect_ratio'] = aspect_ratio
    if use_edits:
        # 参考图：本地项目媒体复用画布现有压缩辅助转 data URI（最长边 1536，远低于 H3
        # 单文件 64MiB / 宽高 [128,8192] 的限制）；公网 URL 原样透传（H3 也支持）。
        body['images'] = []
        for index, ref in enumerate(image_refs, start=1):
            try:
                image_url = _svc._main('reference_to_data_url')(ref, max_size=1536)
            except OSError:
                _raise_unavailable_image_reference(index)
            if not image_url.startswith('data:image/') and _svc.public_reference_target(image_url)[0] != 'public':
                _raise_unavailable_image_reference(index)
            _minimax_check_reference(provider_name, index, image_url)
            body['images'].append({'image_url': image_url})
    base_url = str((provider or {}).get('base_url') or _svc._main('AI_BASE_URL') or '').strip().rstrip('/')
    if not base_url:
        raise HTTPException(status_code=400, detail=f'{provider_name} 未配置 Base URL（国内站默认 https://api.minimax.cn，也可用 https://api.minimaxi.com）')
    # 端点走 provider 端点覆盖机制（image_generation_endpoint / image_edit_endpoint，
    # 见 provider_endpoint_url）——未来本地部署只需把 base_url 指向本地服务，不改代码。
    endpoint = _svc.provider_endpoint_url(provider, 'image_edit_endpoint', '/v1/images/edits') if use_edits else _svc.provider_endpoint_url(provider, 'image_generation_endpoint', '/v1/images/generations')
    timeout = httpx.Timeout(connect=20.0, read=MINIMAX_IMAGE_READ_TIMEOUT, write=120.0, pool=20.0)
    if callable(progress_callback):
        try:
            progress_callback('provider_generating')
        except Exception:
            pass
    from app.services.image_transport import shared_tls_context
    async with _create_upstream_async_client(endpoint, direct=load_upstream_direct(), timeout=timeout, verify=await shared_tls_context()) as client:
        try:
            response = await client.post(endpoint, headers=_svc._main('api_headers')(provider=provider, model=model), json=body)
        except httpx.TimeoutException as exc:
            if AGENT_IMAGE_ATTEMPT.get():
                raise UpstreamImageFailure('请求超时', uncertain=True) from exc
            # 非幂等：超时 ≠ 取消——上游可能仍在生成并计费，严禁自动重发。
            raise HTTPException(status_code=504, detail=f'{provider_name} 图片接口超时（等待 {int(MINIMAX_IMAGE_READ_TIMEOUT)} 秒）。该接口非幂等：请求超时后上游仍可能完成生成并计费，重试前请先确认账号用量，避免重复扣费。') from exc
        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            if AGENT_IMAGE_ATTEMPT.get():
                raise response_failure(response, uncertain=True) from exc
            # 非幂等：失败请求直接报错（429 只做文案提示，不退避重发）。
            raise HTTPException(status_code=exc.response.status_code, detail=_minimax_http_error_detail(provider_name, exc.response)) from exc
        try:
            raw = response.json()
        except Exception:
            raise HTTPException(status_code=502, detail=f'{provider_name} 图片接口返回非 JSON 响应（状态 {response.status_code}）：{(response.text or "")[:300]}')
    image_data, errors = _minimax_collect_result(provider_name, raw)
    if image_data is None:
        # 全失败（含 HTTP 200 但 data[].error 的场景）：按其他协议分支惯例抛错，逐项错误汇总进文案。
        detail = f'{provider_name} 没有返回任何图片'
        if errors:
            detail = f'{detail}：{"；".join(errors)}'
        else:
            detail = f'{detail}（响应：{json.dumps(raw, ensure_ascii=False)[:300]}）'
        raise HTTPException(status_code=502, detail=detail)
    if errors:
        # 成功/失败混合（n>1 才可能出现）：成功图照常返回，失败项不吞掉。
        logger.warning(f'{provider_name} 部分图片项失败，成功项照常返回：{"；".join(errors)}')
    return (image_data, raw)

@functools.lru_cache(maxsize=8)
def _lossless_webp_reference_upload(path, mtime_ns, source_size):
    source_path = Path(path)
    original = source_path.read_bytes()
    fallback = (source_path.name, original, content_type_for_path(path))
    if source_path.suffix.lower() != '.png' or len(original) != source_size:
        return fallback
    try:
        with Image.open(BytesIO(original)) as image:
            image.load()
            if image.mode not in {'RGB', 'RGBA'} or getattr(image, 'n_frames', 1) != 1:
                return fallback
            if image.getexif().get(274, 1) != 1:
                return fallback
            source = image.copy()
            save_options = {'lossless': True, 'method': 4, 'exact': True}
            if image.info.get('icc_profile'):
                save_options['icc_profile'] = image.info['icc_profile']
            if image.info.get('exif'):
                save_options['exif'] = image.info['exif']
        buffer = BytesIO()
        source.save(buffer, 'WEBP', **save_options)
        encoded = buffer.getvalue()
        if len(encoded) >= len(original):
            return fallback
        with Image.open(BytesIO(encoded)) as decoded:
            decoded.load()
            if decoded.size != source.size or decoded.mode != source.mode or decoded.tobytes() != source.tobytes():
                return fallback
        return (f'{source_path.stem}.webp', encoded, 'image/webp')
    except Exception:
        return fallback


def _openai_edit_reference_upload(path, optimize_lossless=False):
    stat = os.stat(path)
    if optimize_lossless:
        return _lossless_webp_reference_upload(os.path.abspath(path), stat.st_mtime_ns, stat.st_size)
    return (os.path.basename(path), Path(path).read_bytes(), content_type_for_path(path))


class _ProgressUpload:
    def __init__(self, stream, size, on_progress):
        self._stream = stream
        self._size = max(0, int(size or 0))
        self._on_progress = on_progress
        self._maximum_position = 0

    def read(self, size=-1):
        chunk = self._stream.read(size)
        try:
            position = int(self._stream.tell())
        except Exception:
            position = self._maximum_position + len(chunk or b'')
        self._maximum_position = max(self._maximum_position, min(self._size, position))
        self._on_progress(self._maximum_position)
        return chunk

    def __getattr__(self, name):
        return getattr(self._stream, name)


def _tracked_edit_uploads(files, report_progress):
    sizes = [len(content) if isinstance(content, bytes) else os.fstat(content.fileno()).st_size
             for _, (_, content, _) in files]
    total = sum(sizes)
    positions = [0] * len(files)
    last_reported = -1

    def report_upload(index, position):
        nonlocal last_reported
        positions[index] = max(positions[index], int(position or 0))
        uploaded = min(total, sum(positions))
        if uploaded == total or uploaded - last_reported >= 256 * 1024:
            last_reported = uploaded
            report_progress('uploading', bytes_done=uploaded, bytes_total=total)
        if total > 0 and uploaded >= total:
            report_progress('provider_generating')

    if total:
        report_progress('uploading', bytes_done=0, bytes_total=total)
    return [(field, (filename, _ProgressUpload(BytesIO(content) if isinstance(content, bytes) else content,
                                              sizes[index], lambda position, index=index: report_upload(index, position)), mime))
            for index, (field, (filename, content, mime)) in enumerate(files)]


def _provider_diagnostic_sensitive_values(prompt, provider_id, preserve_model=False):
    values = [str(prompt or '')]
    # #381：日志标签不再拿 'comfly' 充数——没指定就是没指定，写个假名字会让事后排查认错平台。
    provider_label = str(provider_id or '')
    try:
        provider_key = _svc._main('provider_env_key_value')(provider_label)
    except Exception:
        provider_key = ''
    if provider_key:
        values.append(str(provider_key))
    pinned = _AGENT_BATCH_QUOTA_AUTH.get()
    if pinned and pinned[0] == provider_label:
        values.append(pinned[1])
    try:
        # #381 没改这一行：它只为日志脱敏取“该藏哪个 Key”，不参与选服务商；
        # 选哪一家由 _generate_ai_image_impl 里的 required/exact 决定，整段又在 try 里。
        provider_getter = 'get_api_provider_exact' if preserve_model else 'get_api_provider'
        provider = _svc._main(provider_getter)(provider_label)
    except Exception:
        provider = None
    if isinstance(provider, dict):
        for key in ('api_key', 'wallet_api_key', 'volcengine_secret_access_key'):
            if provider.get(key):
                values.append(str(provider[key]))
        for use_wallet in (False, True):
            try:
                runninghub_key = _svc.runninghub_api_key(provider, use_wallet=use_wallet)
            except Exception:
                runninghub_key = ''
            if runninghub_key:
                values.append(str(runninghub_key))
    for loader_name in ('volcengine_access_key_value', 'volcengine_secret_key_value'):
        try:
            loaded = _svc._main(loader_name)()
        except Exception:
            loaded = ''
        if loaded:
            values.append(str(loaded))
    return values


async def generate_ai_image(prompt, size, quality, model, reference_images=None, provider_id='', *, preserve_model=False, image_parameters=None, progress_callback=None, lock_model=False, approved_provider=None):
    """Provider-boundary diagnostics span around the image generation pipeline.

    Emits one provider.request event and exactly one terminal event
    (provider.response or provider.failed) per call; payloads never enter the
    log — only correlation fields and a redacted exception chain.
    """
    started = time.monotonic()
    provider_label = str(provider_id or '')  # #381：没指定就写空，不拿 comfly 充数
    model_label = str(model or '')
    _diag_emit('provider.request', provider_id=provider_label, model=model_label, state='requested')
    try:
        result = await _generate_ai_image_impl(
            prompt, size, quality, model, reference_images, provider_id=provider_id,
            preserve_model=preserve_model, image_parameters=image_parameters,
            progress_callback=progress_callback, lock_model=lock_model,
            **({'approved_provider': approved_provider} if approved_provider is not None else {}),
        )
    except Exception:
        _diag_emit(
            'provider.failed',
            provider_id=provider_label,
            model=model_label,
            state='failed',
            duration_ms=int((time.monotonic() - started) * 1000),
            exception=sys.exc_info()[1],
            sensitive_values=_provider_diagnostic_sensitive_values(
                prompt,
                provider_label,
                preserve_model=preserve_model,
            ),
        )
        raise
    _diag_emit(
        'provider.response',
        provider_id=provider_label,
        model=model_label,
        state='succeeded',
        duration_ms=int((time.monotonic() - started) * 1000),
    )
    return result


# #41: provider 出站的受控并发 + 429 退避重试（v1 与 legacy 两条生图路径共用）。
# 并发敏感 provider 在多个请求同时在飞时会拒绝其中大部分（例如 8 连发只接受 1 个），
# 因此既要「连发」又不能无界并发：每 provider 一个信号量限制同时在飞请求数，并对 429
# 做有限退避重试。信号量按 event loop 区分存储：同 loop 复用，异 loop 重建。
_PROVIDER_GENERATION_SEMAPHORES = {}
_PROVIDER_GENERATION_SEMAPHORES_LOCK = threading.Lock()


def _provider_generation_semaphore(provider_id: str) -> 'asyncio.Semaphore':
    loop = asyncio.get_running_loop()
    with _PROVIDER_GENERATION_SEMAPHORES_LOCK:
        entry = _PROVIDER_GENERATION_SEMAPHORES.get(provider_id)
        if entry is None or entry[0] is not loop:
            try:
                max_concurrency = max(1, int(os.environ.get('FIREFLY_PROVIDER_GENERATION_MAX_CONCURRENCY', '8') or '8'))
            except (TypeError, ValueError):
                max_concurrency = 8
            entry = (loop, asyncio.Semaphore(max_concurrency))
            _PROVIDER_GENERATION_SEMAPHORES[provider_id] = entry
        return entry[1]


def _retry_after_seconds(response) -> 'Optional[float]':
    """从 429 响应解析 Retry-After（秒数或 HTTP 日期），无则返回 None。"""
    value = str((response.headers.get('retry-after') if hasattr(response, 'headers') else '') or '').strip()
    if not value:
        return None
    try:
        seconds = float(value)
        if seconds >= 0:
            return seconds
    except (TypeError, ValueError):
        pass
    try:
        parsed = email.utils.parsedate_to_datetime(value)
        if parsed is not None:
            return max(0.0, parsed.timestamp() - time.time())
    except (TypeError, ValueError, OverflowError):
        pass
    return None


def _provider_generation_no_retry(provider_id: str) -> bool:
    """#330: 该 provider 的生图协议是否非幂等、必须整体排除自动重试。

    MiniMax H3：请求发出后即使客户端超时/断连，上游仍会完成生成并计费（按 n 张计），
    重试 = 再扣一次——429 也只能报错提示，不得退避重发（见 generate_minimax_provider_image）。
    """
    try:
        target = str(provider_id or '').strip().lower()
        providers = _svc._main('load_api_providers')()
        provider = next((item for item in providers if str((item or {}).get('id') or '').strip().lower() == target), None)
    except Exception:
        return False
    return bool(provider) and is_minimax_provider(provider)


class Image429RetryBudget:
    """One actual image task owns four extra attempts; initial slot submissions are free."""

    MAX_RETRIES = 4

    def __init__(self, timeout_seconds: float):
        self.deadline = time.monotonic() + timeout_seconds
        self.remaining = self.MAX_RETRIES

    def can_retry(self, delay: float = 0) -> bool:
        return time.monotonic() + delay < self.deadline

    def reserve_retry(self, delay: float) -> bool:
        # Siblings share this on a single event loop; reserve before yielding to sleep.
        if self.remaining <= 0 or not self.can_retry(delay):
            return False
        self.remaining -= 1
        return True


async def run_provider_generation_with_backoff(provider_id: str, generate_callable, *args,
                                               retry_budget: Optional[Image429RetryBudget] = None, **kwargs):
    """Retry explicit 429 admission rejection, never ambiguous or accepted submission."""
    semaphore = _provider_generation_semaphore(str(provider_id or 'default'))
    from firefly_generation import requested_image_action
    # Agent 自管预算；按次确认的画布操作与 MiniMax 即使在 429 下也不允许自动重发。
    single = (AGENT_IMAGE_ATTEMPT.get() or kwargs.get('approved_provider') is not None
              or bool(requested_image_action(kwargs.get('image_parameters')))
              or _provider_generation_no_retry(str(provider_id or '')))
    max_attempts = 1 + Image429RetryBudget.MAX_RETRIES
    try:
        configured = int(os.environ.get('FIREFLY_PROVIDER_429_RETRY_ATTEMPTS') or max_attempts)
        attempts = max(1, min(max_attempts, configured))
    except (TypeError, ValueError):
        attempts = max_attempts
    try:
        backoff = float(os.environ.get('FIREFLY_PROVIDER_429_BACKOFF_SECONDS', '0.5') or '0.5')
    except (TypeError, ValueError):
        backoff = 0.5
    if retry_budget is None and not single and attempts > 1:
        retry_budget = Image429RetryBudget(image_generation_task_timeout_seconds())
    retry_error = None
    with _image_upload_retry_scope():
        for attempt in range(1 if single else attempts):
            async with semaphore:
                if retry_error is not None and not retry_budget.can_retry():
                    raise retry_error
                try:
                    return await generate_callable(*args, **kwargs)
                except (httpx.HTTPStatusError, UpstreamImageFailure) as exc:
                    failure = provider_failure(exc)
                    if (attempt + 1 >= attempts or single or failure.upstream_status != 429 or failure.uncertain
                            or getattr(exc, 'upstream_task_id', '') or classify_generation_failure(
                                failure.detail, failure.upstream_status, provider_id, error_code=failure.error_code,
                            ).code != 'RATE_LIMITED'):
                        raise
                    delay = (retry_after_seconds(failure.retry_after) if failure.retry_after is not None else
                             backoff * (attempt + 1) * random.uniform(0.8, 1.2))
                    delay = max(1.0, min(delay, 60.0))
                    if not retry_budget.reserve_retry(delay):
                        raise
                    retry_error = exc
            log_net_error(f'生图 429 限流，退避重试 attempt={attempt + 1} provider={provider_id}', retry_error)
            await asyncio.sleep(delay)


def fal_queue_paths(base_url, endpoint, request_id='', prefix='fal'):
    """fal 队列三个端点的 URL 拼接（中转商将 queue.fal.run 反代到自己的 /fal 前缀）。

    base_url 不带 /v1：comfly 的 fal 兼容层挂在站点根，{BASE}/fal/{model}。
    """
    root = str(base_url or '').strip().rstrip('/')
    if root.lower().endswith('/v1'):
        root = root[:-3].rstrip('/')
    prefix = str(prefix or 'fal').strip().strip('/')
    model_path = str(endpoint or '').strip().strip('/')
    base = f'{root}/{prefix}/{model_path}'
    if not request_id:
        return base
    rid = str(request_id).strip().strip('/')
    return {'request': base, 'status': f'{base}/requests/{rid}/status', 'result': f'{base}/requests/{rid}'}


def fal_resolution_upscale_factor(value):
    """画布分辨率档位 → fal 高清修复的 upscale_factor（1k=1×/2k=2×/4k=4×）。

    只在服务商未显式配定 upscale_factor 时作为默认，不覆盖 fal_request.params。
    """
    tier = str(value or '').strip().lower()
    return {'1k': 1, '1080p': 1, '720p': 1, '2k': 2, '4k': 4}.get(tier)


def fal_submit_body(model, image_url, params, resolution=None, model_by_resolution=None):
    """组装 fal 队列提交体：model 只出现在 URL，参数来自服务商配置（fal_request.params）。

    fal 的 schema 是严格的：多余的 size/aspect_ratio/quality 会被 422 拒，
    所以这里只发 image_url + 配置的参数，最多从画布档位补 upscale_factor / model。
    """
    body = {str(key): value for key, value in (params or {}).items() if str(key).strip()}
    if image_url:
        body['image_url'] = image_url
    tier = str(resolution or '').strip().lower()
    if 'upscale_factor' not in body:
        factor = fal_resolution_upscale_factor(tier)
        if factor:
            body['upscale_factor'] = factor
    if 'model' not in body and model_by_resolution:
        engine = model_by_resolution.get(tier)
        if engine:
            body['model'] = engine
    return body


def fal_same_origin(base_url, candidate):
    try:
        base, url = httpx.URL(base_url), httpx.URL(candidate)
    except (httpx.InvalidURL, TypeError):
        return False
    return (
        url.scheme in ('https', 'http') and bool(url.host)
        and not (url.userinfo or url.fragment)
        and (base.scheme, base.host, base.port) == (url.scheme, url.host, url.port)
    )


def fal_request_urls(base_url, model, request_id, submitted, prefix='fal'):
    """轮询/取结果的地址：只相信同源，否则用本地前缀重建。

    中转商把 fal 官方的 status_url/response_url（https://queue.fal.run/…）原样回填，
    直连会绕过中转鉴权（fal 官方用 `Authorization: key`，不是 Bearer）→ 必须换回自己域名。
    """
    own = fal_queue_paths(base_url, model, request_id, prefix)
    provided = {'status': submitted.get('status_url'), 'result': submitted.get('result_url') or submitted.get('response_url')}
    return {
        name: url if isinstance(url, str) and fal_same_origin(base_url, url) else own[name]
        for name, url in provided.items()
    }


FAL_ERROR_HINTS = {
    'no_upstream_key': '这是渠道侧问题：服务商的 fal 上游密钥池里没有可用 key（未接入或额度耗尽），画布无法绕过。请在服务商后台为 fal 渠道补密钥/额度，或换一个已开通 fal 的渠道。',
    'invalid_api_key': '服务商拒绝了本次鉴权（token 无效或已过期），请在 API 平台管理里更新该服务商的 Key。',
    'model_not_found': '服务商没有这个 fal 端点：请核对 image_model_capabilities[model].fal_request.endpoint 与服务商实际模型名。',
    'insufficient_quota': '服务商余额/额度不足，高清修复无法提交。',
}


def fal_error_detail(provider_name, stage, response):
    """把中转/fal 众层嵌套的错误体拆成人能读的一句，并补上可行动的下一步。

    中转常见形态：{code:'fail_submit_task', message:'{"error":{"message":...,"code":"no_upstream_key"}}'}
    —— 外层 code 无用，真正的错误码被包在 message 的字符串 JSON 里。
    """
    raw = str(response.text or '').strip()
    code = ''
    message = ''
    try:
        data = json.loads(raw)
    except Exception:
        data = None
    if isinstance(data, dict):
        code = str(data.get('code') or '').strip().lower()
        message = str(data.get('message') or '').strip()
        inner = None
        try:
            inner = json.loads(message)
        except Exception:
            inner = None
        if isinstance(inner, dict):
            error = inner.get('error') if isinstance(inner.get('error'), dict) else inner
            code = str(error.get('code') or code).strip().lower()
            message = str(error.get('message') or message).strip()
        elif isinstance(data.get('error'), dict):
            error = data['error']
            code = str(error.get('code') or code).strip().lower()
            message = str(error.get('message') or message).strip()
    hint = FAL_ERROR_HINTS.get(code, '')
    status = int(getattr(response, 'status_code', 0) or 0)
    if not hint and status == 422:
        hint = 'fal 的 schema 很严：提交体里多出 upscale 模型不吃的字段会被直接拒。请检查 image_model_capabilities[model].fal_request.params。'
    if not hint and status == 429:
        hint = 'fal 队列已满或被限流，稍后重试；也可降低档位避开高峰。'
    if not hint and status in {502, 503, 504}:
        hint = '上游服务不可用，稍后重试；若持续如此，请在服务商后台查该渠道状态。'
    detail = f'{provider_name} fal {stage}失败（HTTP {status}）'
    if code:
        detail += f'，上游错误码 {code}'
    body_text = message or raw[:200]
    if body_text:
        detail += f'：{body_text[:240]}'
    if hint:
        detail += f'。{hint}'
    return detail


async def generate_fal_queue_image(client, base_url, provider, model, image_refs, params, *, prefix='fal', progress_callback=None, resolution=None, model_by_resolution=None, binding_model=None):
    """fal.ai 队列协议：提交 → 轮询 status → 拉取结果（Topaz 高清修复等 image-to-image 模型）。

    必须提供参考图：fal 高清修复类模型没有「文生图」语义，提前提而不是让上游 422。
    """
    paths = fal_queue_paths(base_url, model, prefix=prefix)
    _require_image_reference_limit(image_refs, 1)
    if not image_refs:
        raise HTTPException(status_code=400, detail='高清修复模型需要一张参考图（选一张画布上的图作为输入）')
    # fal 不会拉本机路径：站内参考图必须先公网化（图床 → PUBLIC_MEDIA_BASE_URL 公网基址）。
    try:
        image_url = await _svc.fal_reference_public_url(image_refs[0])
    except HTTPException as exc:
        if AGENT_IMAGE_ATTEMPT.get():
            raise UpstreamImageFailure('参考图公网 URL 上传失败', code='ref_upload_failed') from exc
        raise
    if not image_url:
        _raise_unavailable_image_reference(1)
    body = fal_submit_body(model, image_url, params, resolution, model_by_resolution)
    headers = _svc._main('api_headers')(provider=provider, model=model)
    response = await client.post(paths, headers=headers, json=body)
    if response.status_code >= 400:
        if AGENT_IMAGE_ATTEMPT.get():
            raise response_failure(response)
        provider_name = provider.get('name') or provider['id']
        raise HTTPException(status_code=response.status_code, detail=fal_error_detail(provider_name, '任务提交', response))
    try:
        submitted = response.json()
    except (ValueError, UnicodeError) as exc:
        raise _fal_unknown_outcome() from exc
    if not isinstance(submitted, dict):
        raise _fal_unknown_outcome()
    request_id = str(submitted.get('request_id') or submitted.get('requestId') or submitted.get('id') or '').strip()
    if not request_id:
        if extract_image_flexible(submitted):
            # 部分中转源站同步回结果：直接当完成体处理，不再轮询。
            return _FalQueueResponse(submitted)
        raise _fal_unknown_outcome()
    mark_accepted()
    request_urls = fal_request_urls(base_url, model, request_id, submitted, prefix)
    if checkpoint := IMAGE_POLL_RECEIPT.get():
        await checkpoint(request_id, provider, binding_model or model, headers=headers, fal={
            'endpoint': model, 'prefix': prefix, 'status': request_urls['status'], 'result': request_urls['result'],
        })
    payload = await poll_fal_image_queue(
        client, provider, request_id, request_urls, headers, progress_callback=progress_callback,
    )
    return _FalQueueResponse(payload)


async def _generate_soon_h3_fal(prompt, size, model, references, provider, parameters, progress, *, channel):
    from app.services import soon_h3_fal as h3, soon_native_recovery

    checkpoint = IMAGE_POLL_RECEIPT.get()
    if checkpoint is None:
        # Do not admit a paid queue request that this entry point cannot recover.
        raise HTTPException(status_code=400, detail='Soon H3 队列生图需要使用支持回执恢复的项目生图入口。')
    images, masks = _split_image_reference_roles(references)
    if masks:
        raise HTTPException(status_code=400, detail='Soon H3 编辑不支持蒙版参考图。')
    _require_image_reference_limit(images, h3.REFERENCE_LIMIT)
    operation = 'edit' if images else 'text-to-image'
    endpoint = f'minimax/h3-image/{operation}'
    # #683: Keep the original Fal body on both channels; leave prompt expansion to the provider.
    body = {'prompt': prompt, **h3.wire_fields(size, parameters or {}), 'num_images': 1, 'sync_mode': False}
    if images:
        values = []
        for index, ref in enumerate(images):
            value = await asyncio.to_thread(_generation_reference_to_data_url, ref, max_edge=2048)
            if not value.startswith(('https://', 'data:image/')):
                _raise_unavailable_image_reference(index + 1)
            values.append(value)
        body['image_urls'] = values
    submit_url = f'{h3.ORIGIN}{h3.QUEUES[channel]}/{operation}'
    headers = h3.channel_headers(_svc._main('api_headers')(provider=provider, model=model), channel)
    sensitive = (prompt, *h3.sensitive_receipt_headers(headers), *body.get('image_urls', ()))
    from app.services.image_transport import shared_tls_context
    async with _create_image_transport_client(
        provider, client_factory=httpx.AsyncClient, phase_tag='generate', max_upload_retries=0,
        timeout=AI_REQUEST_TIMEOUT, target_url=h3.ORIGIN, direct=load_upstream_direct(),
        verify=await shared_tls_context(),
    ) as client:
        # H3 的查询和取消只能使用 ACK 绑定的私有地址，不能把提交号当作 fal request_id。
        client_id = soon_native_recovery.new_client_task_id()
        await checkpoint(client_id, provider, model, headers=headers, h3_channel=channel, h3_dispatch=True)
        try:
            with openai_image_submit_boundary(prompt, provider):
                response = await client.post(submit_url, headers={**headers, soon_native_recovery.CLIENT_TASK_HEADER: client_id},
                                             json=body, follow_redirects=False)
        except httpx.HTTPError as exc:
            raise _fal_unknown_outcome(h3_channel=channel) from exc
        if response.status_code >= 300:
            # Some gateways echo the credential without the Authorization scheme.
            submit_secrets = (*sensitive, *(strip_auth_scheme(value) for name, value in headers.items()
                                            if name.lower() == 'authorization'))
            error = h3.h3_submit_rejection(response, channel=channel, sensitive=submit_secrets)
            if error is not None:
                raise error
            raise _fal_unknown_outcome(h3_channel=channel)
        try:
            submitted = response.json()
        except ValueError as exc:
            raise _fal_unknown_outcome(h3_channel=channel) from exc
        if not isinstance(submitted, dict):
            raise _fal_unknown_outcome(h3_channel=channel)
        request_id = str(submitted.get('request_id') or '')
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', request_id):
            raise _fal_unknown_outcome(h3_channel=channel)
        mark_accepted()
        urls = h3.receipt_urls(submitted, request_id, channel=channel, endpoint=endpoint)
        crossed = h3.has_cross_channel_receipt(submitted, request_id, channel=channel)
        before_poll = await checkpoint(request_id, provider, model, headers=headers, fal={
            'endpoint': endpoint, 'prefix': h3.CHANNEL_PREFIXES[channel], **urls,
            **({'channel_mismatch': True} if crossed else {}),
        }, soon_h3=True, h3_channel=channel)
        if crossed or not (urls['status'] and urls['result']):
            raise _fal_unknown_outcome(request_id, h3_channel=channel)
        raw = await poll_fal_image_queue(client, provider, request_id, urls, headers,
                                         progress_callback=progress, h3_channel=channel, sensitive=sensitive,
                                         before_poll=before_poll)
    return extract_image(raw), raw


def _fal_unknown_outcome(request_id='', *, h3_channel=None):
    label = 'fal'
    if h3_channel:
        from app.services import soon_h3_fal as h3
        label = h3.task_label(h3_channel)
    detail = f'无法确认 {label} 任务是否完成，可能已扣费；系统不会自动重发。'
    if request_id:
        detail += f' request_id={request_id}'
    error = HTTPException(status_code=504 if request_id else 502, detail=detail)
    error.submission_unknown = True
    error.upstream_task_id = request_id
    return error


async def poll_fal_image_queue(client, provider, request_id, request_urls, headers, *,
                               progress_callback=None, h3_channel=None, sensitive=(), before_poll=None):
    """Poll only the selected endpoints; a completed status does not reset the result deadline."""
    budget = asyncio.timeout(RESPONSES_POLL_MAX_SECONDS)
    last_retry_status = None
    if h3_channel:
        from app.services import soon_h3_fal as h3

    async def query(name, stage):
        nonlocal last_retry_status
        while True:
            # An executor worker survives Future.cancel(); don't start another GET after local cancel.
            if before_poll is not None:
                before_poll()
            delay = RESPONSES_POLL_INTERVAL
            try:
                response = await client.get(request_urls[name], headers=headers, follow_redirects=False)
                status = response.status_code
                if 500 <= status < 600 or status in (408, 425, 429):
                    last_retry_status = status
                    try:
                        retry_after = _retry_after_seconds(response)
                    except OSError:
                        retry_after = None
                    if retry_after is not None:
                        delay = max(delay, min(30.0, retry_after))
                elif status >= 300:
                    if h3_channel:
                        error = (h3.h3_rejection(response, channel=h3_channel, sensitive=sensitive, stage=stage,
                                                 confirmed=True) if name == 'result' else None)
                        raise error or _fal_unknown_outcome(request_id, h3_channel=h3_channel)
                    if AGENT_IMAGE_ATTEMPT.get() and name == 'status':
                        raise response_failure(response, uncertain=True)
                    # fal 查询地址可能带签名；原始响应不能进入端点错误或生成历史。
                    error = HTTPException(status_code=status if name == 'status' else 502,
                                          detail=f'fal {stage}失败（HTTP {status}）')
                    error.upstream_status = status
                    raise error
                else:
                    payload = response.json()
                    if isinstance(payload, dict):
                        return payload
            except (httpx.TimeoutException, httpx.NetworkError, httpx.ProxyError, httpx.RemoteProtocolError,
                    httpx.DecodingError, json.JSONDecodeError, UnicodeDecodeError):
                pass
            await asyncio.sleep(delay)

    try:
        async with budget:
            unknown_streak = 0
            while True:
                status_payload = await query('status', '任务状态查询')
                outcome, status = image_query_outcome(status_payload, fal=True)
                if outcome == 'completed':
                    break
                if outcome == 'failed':
                    if h3_channel:
                        error = HTTPException(status_code=502, detail=f'{h3.task_label(h3_channel)}明确返回任务失败。')
                        error.provider_confirmed_failure = True
                        raise error
                    logs = ' | '.join(str(item)[:200] for item in (status_payload.get('logs') or [])[:4])
                    error = HTTPException(status_code=502, detail=f"fal 任务失败（{status}）：{logs or '上游未给出日志'}")
                    error.provider_confirmed_failure = True
                    raise error
                # #235: Allow a single unknown response; only consecutive provider observations stop polling.
                unknown_streak = unknown_streak + 1 if status in IMAGE_TASK_UNKNOWN_STATUSES else 0
                if unknown_streak >= IMAGE_TASK_UNKNOWN_TERMINAL_AFTER:
                    if h3_channel:
                        raise _fal_unknown_outcome(request_id, h3_channel=h3_channel)
                    raise HTTPException(status_code=502, detail=f'fal 任务不存在或状态未知（request_id={request_id}，连续 {unknown_streak} 次状态查询返回 {status}），请确认请求 ID 后显式重试')
                if callable(progress_callback):
                    try:
                        progress_callback('provider_generating', queue_position=status_payload.get('queue_position'), fal_status=status)
                    except Exception:
                        pass
                await asyncio.sleep(RESPONSES_POLL_INTERVAL)
            payload = await query('result', '结果拉取')
            if h3_channel:
                payload = h3.result_payload(payload, request_id)
                if payload is None:
                    raise _fal_unknown_outcome(request_id, h3_channel=h3_channel)
            payload.setdefault('request_id', request_id)
            return payload
    except Exception as exc:
        if not isinstance(exc, TimeoutError) or not budget.expired():
            exc.upstream_task_id = request_id
            raise
    error = _fal_unknown_outcome(request_id, h3_channel=h3_channel)
    error.upstream_status = last_retry_status
    raise error


class _FalQueueResponse:
    """把 fal 队列结果体适配成与 HTTP 响应同形的对象，复用调用点的统一尾段。"""

    status_code = 200
    text = ''

    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


# #493: conservative prepared-image SUM policy, not a discovered vendor/JSON hard limit.
async def _generate_soon_url_candidate(prompt, size, quality, model, reference_images=None, *, provider, image_parameters=None, progress_callback=None):
    """Retain the explicitly configured paid-candidate entry for body comparisons."""
    if effective_protocol(provider, model) != 'openai' or effective_image_request_mode(provider, model) != 'openai-json':
        raise HTTPException(status_code=400, detail='候选调用需要显式配置既有 OpenAI 协议和 openai-json 图片模式')
    return await _generate_ai_image_impl(prompt, size, quality, model, reference_images,
        provider_id=provider['id'], preserve_model=True, image_parameters=image_parameters,
        progress_callback=progress_callback, lock_model=True, approved_provider=provider)


def _soon_seedream_wire_profile(provider, model):
    if not is_soon_provider(provider):
        return None
    bounded = match_bounded_image_model_spec(model, load_specs()['image_models'], soon=True)
    if not bounded or not (alignment := soon_image_size_alignment(provider, model, bounded[1])):
        return None
    return bounded[1], alignment


def image_request_wire_spec(provider, model, size, quality, image_parameters=None, *, preserve_model=False,
                            lock_model=False, default_base_url='', has_images=False, has_masks=False, minimax=False):
    """Compute provider fields without serializing a request or opening references."""
    params = image_parameters or {}
    if minimax:
        return {'model': model, 'mode': 'minimax', 'fields': {'size': 'auto',
                'area': _minimax_area(params.get('resolution')),
                'output_format': _minimax_output_format(params.get('output_format'))}}

    comfly = is_comfly_image_provider(provider, default_base_url)
    route = route_openai_image_request(provider, model, size, lock_model=lock_model)
    routed = dict(route['params'])
    if preserve_model:
        routed.update({key: value for key, value in params.items()
                       if key in {'aspect_ratio', 'resolution'} and value not in (None, '')})
    model = route['model']
    if not comfly and (profile := _soon_seedream_wire_profile(provider, model)):
        spec, alignment = profile
        size = bounded_seedream_size(size, {**routed, **params}, spec, alignment)
        size_fields = {'size': size}
        configured_mode = effective_image_request_mode(provider, model)
        mode = 'openai' if has_images or has_masks else configured_mode
        quality = str(quality or '').strip().lower()
        omit = route.get('omit') or ()
        quality_fields = ({'quality': quality} if configured_mode == 'openai' and quality in {'low', 'medium', 'high'}
                          and (has_images or 'quality' not in omit) else {})
        # #584: Soon edits retain multipart and #590's receipt; only the geometry fields change.
        return {'model': model, 'mode': mode, 'fields': {**size_fields, **quality_fields}, 'size': size,
                'size_fields': size_fields, 'params': {}, 'quality_fields': quality_fields,
                'gpt2': False, 'comfly': False, 'apimart': False,
                'reference_limit': spec['limits']['max_reference_images']}
    if preserve_model and routed.get('resolution') and (banana_model_family(model) or looks_like_gemini_image_model(model)):
        routed['image_size'] = str(routed['resolution']).upper()
    omit = set(route.get('omit') or ())
    # #274：模型声明不吃的参数不能随画布选项透传，否则严格服务商直接 400（MOSS 实测 aspect_ratio/resolution/quality）。
    for key in omit:
        routed.pop(key, None)
    gpt2 = is_gpt_image_2_model(model)
    if gpt2:
        # gpt-image 家族（含 gpt-image-2.5-flare/-sunburst）只接受 size，
        # 必须把画布的 比例+档位 换算成合规像素，不能透传 aspect_ratio/resolution。
        if routed.get('aspect_ratio') or routed.get('resolution'):
            size = gpt_image_2_request_size(size, routed.pop('aspect_ratio', None), routed.pop('resolution', None))
        else:
            # 没有比例/档位参数时，也不能把超出服务商硬约束的像素直接发出去（如 4K 正方形 4096）。
            size = gpt_image_2_request_size(size)
    else:
        # #274 / ADR 0006：H3/5.5 由项目路由预检区间；MOSS 等通用适配仍需在发送前
        # 把档位压到合规像素，只缩分辨率、不改合法比例。经典入口也依靠这层约束。
        spec = model_spec_for(model) or {}
        limits = spec.get('limits') or {}
        if not spec.get('soon_only') and any(limits.get(key) for key in ('max_edge', 'max_pixels', 'min_pixels', 'max_ratio')):
            size = clamp_size_to_spec(size, limits)
    apimart = is_apimart_provider(provider)
    mode = effective_image_request_mode(provider, model)
    if comfly:
        if mode in {'openai', 'openai-json'}:
            seedream = match_seedream_image_spec(model, load_specs()['image_models'])
            if seedream and seedream[0] == 'seedream-v5.0':
                # #583: aspect_ratio suppresses size in all three comfly serializers.
                spec = seedream[1]
                size = bounded_seedream_size(size, {**routed, **params}, spec, spec['soon_size_multiple'])
                routed.pop('aspect_ratio', None)
        routed.pop('resolution', None)
    quality = str(quality or '').strip().lower()
    quality = quality if quality in {'low', 'medium', 'high'} else ''
    size_fields = {} if routed.get('aspect_ratio') else {'size': size}
    quality_fields = {}
    if mode == 'openai-responses':
        size_fields = ({'size': size if preserve_model else responses_proxy_tool_size(size)}
                       if size and str(size).strip().lower() != 'auto' else {})
        fields = dict(size_fields)
        if quality:
            fields['quality'] = quality
    elif mode == 'openai-video-proxy':
        fields = {'aspect_ratio': routed.get('aspect_ratio') or runninghub_aspect_from_size(size, '1:1')}
        if routed.get('resolution'):
            fields['resolution'] = routed['resolution']
    elif mode == 'fal':
        fields = {}
    elif mode == 'openai-json':
        fields = {**size_fields, **routed}
    elif apimart:
        apimart_size, resolution = ((size, str(params.get('resolution') or ''))
                                    if preserve_model else apimart_size_resolution(size))
        fields = {'size': apimart_size, 'resolution': resolution}
        if preserve_model and routed.get('aspect_ratio'):
            fields['aspect_ratio'] = routed['aspect_ratio']
    else:
        if quality and (gpt2 and not has_images and not has_masks
                        or not comfly and (has_images or 'quality' not in omit)):
            quality_fields['quality'] = quality
        fields = {**size_fields, **routed, **quality_fields}
    return {'model': model, 'mode': mode, 'fields': fields, 'size': size, 'size_fields': size_fields,
            'params': routed, 'quality_fields': quality_fields, 'gpt2': gpt2, 'comfly': comfly, 'apimart': apimart}


async def _generate_ai_image_impl(prompt, size, quality, model, reference_images=None, provider_id='', *, preserve_model=False, image_parameters=None, progress_callback=None, lock_model=False, approved_provider=None):
    def report_progress(phase, **details):
        if not callable(progress_callback):
            return
        try:
            progress_callback(phase, **details)
        except Exception:
            pass

    require_project_media_values_scope([str((ref.get('url') if isinstance(ref, dict) else getattr(ref, 'url', '')) or '').strip() for ref in reference_images or [] if str((ref.get('url') if isinstance(ref, dict) else getattr(ref, 'url', '')) or '').strip()])
    from firefly_generation import requested_image_action
    action = requested_image_action(image_parameters)
    # #381: An unavailable selected provider must not silently route to another account.
    provider = approved_provider if approved_provider is not None else (
        _svc._main('get_api_provider_exact')(provider_id) if preserve_model or action else _svc._main('get_api_provider_required')(provider_id))
    runware_model = str(model or '').strip().casefold() == SOON_RUNWARE_NB3_MODEL
    if action == 'matting' and runware_model:
        _require_image_action(action, image_parameters, reference_images, provider, model, runware=True)
        image_parameters = {**image_parameters, 'resolution': '1k', 'background': 'transparent', 'output_format': 'png'}
    elif action or image_requests_8k(size, image_parameters):
        if not action and not is_gemini_nb3_native_route(provider, model):
            raise HTTPException(status_code=400, detail='只有原生 Nano Banana 3 支持 8K。')
        # soon 的自动参考图 edits 路由无法传递原生画布操作参数，也不支持 8K。
        return await generate_gemini_provider_image(prompt, size, model, reference_images, provider, image_parameters,
                                                    progress_callback=progress_callback)
    from app.services import soon_h3_fal as h3
    if channel := h3.model_channel(model):
        if h3.matches(provider, model):
            return await _generate_soon_h3_fal(prompt, size, model, reference_images, provider,
                                               image_parameters, progress_callback, channel=channel)
        if channel == 'media':
            raise HTTPException(status_code=400, detail='MiniMax H3 media 渠道仅支持 Soon 官方接口。')
    if runware_model:
        from app.services import soon_runware
        if soon_runware.runware_nb3_matches(provider, model):
            return await soon_runware.runware_nb3_generate(prompt, size, model, reference_images, provider,
                                                           image_parameters, progress_callback)
        if action:
            raise HTTPException(status_code=400, detail='单个物体抠图只支持 soon 的 Runware 通道。')
    edit_provider = provider
    if any(not is_explicit_image_mask(ref) for ref in reference_images or []):
        edit_provider = _soon_reference_edit_provider(provider, model)
    soon_reference_edit = edit_provider is not provider
    if (not soon_reference_edit and is_gemini_nb3_native_route(provider, model)
            and _native_nb3_requested_format(image_parameters) != 'jpeg'):
        return await generate_gemini_provider_image(prompt, size, model, reference_images, provider, image_parameters,
                                                    progress_callback=progress_callback)
    if soon_reference_edit and any(is_explicit_image_mask(ref) for ref in reference_images or []):
        raise HTTPException(status_code=400, detail=MASK_NEEDS_RUNWARE)
    runtime_provider = edit_provider if soon_reference_edit else _soon_url_auto_provider(provider, model)
    if runtime_provider is not provider:
        provider = runtime_provider
        # Keep the routed model and explicit ratio/resolution for both verified Soon profiles.
        preserve_model = lock_model = True
    if provider['id'] == 'modelscope':
        return await generate_modelscope_provider_image(prompt, size, model, reference_images, provider)
    if is_codex_provider(provider):
        return await generate_codex_provider_image(prompt, size, model, reference_images, provider)
    if is_gemini_cli_provider(provider):
        return await generate_gemini_cli_provider_image(prompt, size, model, reference_images, provider)
    if is_comfyui_provider(provider):
        # #331：本地 ComfyUI 直接吃画布的 aspect_ratio + resolution 档；显式尺寸走适配器内的 8 倍数换算。
        return await generate_comfyui_provider_image(
            prompt,
            size,
            model,
            reference_images,
            provider,
            image_parameters=image_parameters,
            progress_callback=progress_callback,
        )

    if is_runninghub_provider(provider):
        return await generate_runninghub_provider_image(prompt, size, model, reference_images, provider, image_parameters)
    if effective_protocol(provider, model) == 'gemini':
        return await generate_gemini_provider_image(prompt, size, model, reference_images, provider, image_parameters,
                                                    progress_callback=progress_callback)
    if is_volcengine_provider(provider):
        return await generate_volcengine_provider_image(prompt, size, model, reference_images, provider, preserve_model, image_parameters)
    if is_minimax_provider(provider):
        # #330: MiniMax H3（国内站）——非幂等计费，严禁自动重试；按是否连接参考图自动切换 edits/generations 端点。
        return await generate_minimax_provider_image(prompt, size, model, reference_images, provider, image_parameters=image_parameters, progress_callback=progress_callback)
    image_refs, mask_refs = _split_image_reference_roles(reference_images)
    default_base_url = '' if provider.get('base_url') else _svc._main('AI_BASE_URL')
    if soon_reference_edit:
        config = gemini_image_config(size, image_parameters)
        image_size = config['imageSize']
        # The edit form accepts tier names only; pixel-sized variants still use the existing size-to-tier mapping.
        if image_size not in {'1K', '2K', '4K'}:
            image_size = apimart_size_resolution(size)[1].upper()
        wire = {'model': model, 'size': size, 'mode': 'openai', 'gpt2': False, 'apimart': False, 'comfly': False,
                'fields': {'aspect_ratio': config['aspectRatio'], 'image_size': image_size, 'response_format': 'url'}}
        if (spec_limit := _spec_reference_limit(model)) is not None:
            wire['reference_limit'] = spec_limit
    else:
        wire = image_request_wire_spec(provider, model, size, quality, image_parameters, preserve_model=preserve_model,
                                       lock_model=lock_model, default_base_url=default_base_url,
                                       has_images=bool(image_refs), has_masks=bool(mask_refs))
    model, size, image_request_mode = wire['model'], wire['size'], wire['mode']
    is_gpt2, is_apimart = wire['gpt2'], wire['apimart']
    is_comfly_provider = inline_base64 = wire['comfly']
    base_url = (provider.get('base_url') or default_base_url).rstrip('/')
    if not base_url:
        raise HTTPException(status_code=400, detail=f"{provider.get('name') or provider['id']} 未配置 Base URL")
    gen_url = _svc.provider_endpoint_url(provider, 'image_generation_endpoint', '/v1/images/generations')
    edit_url = _svc.provider_endpoint_url(provider, 'image_edit_endpoint', '/v1/images/edits')
    # #493：体积预算在各分支内按 client.build_request 的实际序列化结果判定，这里只限张数；按参考图字节求和会误拒。
    reference_limit = 6 if image_request_mode == 'openai-video-proxy' else wire.get('reference_limit', ONLINE_IMAGE_REFERENCE_MAX)
    _require_image_reference_limit(image_refs, min(ONLINE_IMAGE_REFERENCE_MAX, reference_limit))
    from app.services import soon_native_recovery
    # #590/#729: Only Soon's verified endpoints support the early receipt contract.
    soon_edit_url = soon_native_recovery.async_image_endpoint(edit_url, b'/v1/images/edits')
    soon_json_url = soon_native_recovery.async_image_endpoint(gen_url, b'/v1/images/generations')
    # #249/#729: generation time belongs to read, never connect, upload or pool checkout.
    phased_timeout = is_gpt2 or is_apimart or image_refs or image_request_mode in {
        'openai-json', 'openai-video-proxy', 'openai-responses', 'fal'}
    request_timeout = (httpx.Timeout(connect=20.0, read=AI_REQUEST_TIMEOUT, write=120.0, pool=20.0)
                       if phased_timeout else AI_REQUEST_TIMEOUT)
    from app.services.image_transport import shared_tls_context
    async with _create_image_transport_client(provider, client_factory=httpx.AsyncClient, phase_tag='generate', max_upload_retries=2, timeout=request_timeout, target_url=(gen_url, edit_url, base_url), direct=load_upstream_direct(), verify=await shared_tls_context()) as client:
        response = None
        contradictory_edit = False
        prior_json_acceptance = False
        submit = None

        async def recover_soon_image(cause):
            # 不回到预算循环：丢失的是响应，不是一次可以重发的拒绝。
            raw = await submit.recover(cause, progress_callback)
            image = _with_soon_reference_nb3_format(extract_image(raw), model, image_parameters, soon_reference_edit)
            return {**image, 'recovered_via': soon_native_recovery.RECOVERED_VIA}, raw

        async def send_openai_image_json(request):
            nonlocal prior_json_acceptance
            with openai_image_submit_boundary(prompt, provider, prior_acceptance=prior_json_acceptance):
                sent = await (submit.send(request) if submit else client.send(request))
            if sent.status_code == 413 and not prior_json_acceptance:
                try:
                    raw = sent.json()
                except ValueError:
                    pass
                else:
                    # A later connect error cannot make an earlier receipt or result unissued.
                    prior_json_acceptance = (has_image_acceptance_evidence(raw)
                                             or isinstance(raw, dict) and bool(extract_task_id(raw)))
                    if submit and prior_json_acceptance:
                        raise response_failure(sent, uncertain=True)
            return sent

        async def post_openai_edits(edit_files):
            data = {'model': model, 'prompt': prompt}
            if is_comfly_provider:
                data['response_format'] = 'url'
            data.update(wire['fields'])
            headers = _svc._main('api_headers')(json_body=False, provider=provider, model=model)
            submit_url = soon_edit_url or edit_url
            if soon_edit_url:
                headers = {**headers, 'x-studio-channel-group': 'default', 'x-studio-request-model': model}
            if not submit and not callable(progress_callback):
                # HTTPX computes multipart length without reading the files. Its generated boundaries have fixed length.
                length = httpx.Request('POST', submit_url, headers=headers, data=data, files=edit_files).headers['content-length']
                with openai_image_submit_boundary(prompt, provider):
                    return await client.post(submit_url, headers=headers, data=data, files=edit_files), int(length)
            request = client.build_request('POST', submit_url, headers=headers, data=data, files=edit_files)
            request_headers = getattr(request, 'headers', None)
            if request_headers is None:
                request_headers = httpx.Request('POST', submit_url, headers=headers, data=data, files=edit_files).headers
            with openai_image_submit_boundary(prompt, provider):
                response = await (submit.send(request) if submit else client.send(request, stream=True))
            total_header = str(response.headers.get('content-length') or '').strip()
            response_total = int(total_header) if total_header.isdigit() else 0
            report_progress('receiving', bytes_done=0, bytes_total=response_total)
            content = await response.aread()
            report_progress('receiving', bytes_done=len(content), bytes_total=response_total or len(content))
            return response, int(request_headers['content-length'])
        if image_request_mode == 'fal':
            # 支持 comfly /fal/ 前缀。body 参数由服务商 fal_request.params 决定，不下发 model/size/quality。
            fal_spec = fal_request_spec(provider, model)
            response = await generate_fal_queue_image(
                client, base_url, provider, fal_spec['endpoint'] or model, image_refs, fal_spec['params'],
                prefix=fal_spec['path_prefix'], progress_callback=progress_callback,
                resolution=(image_parameters or {}).get('resolution'), model_by_resolution=fal_spec['model_by_resolution'],
                binding_model=model,
            )
        elif image_request_mode == 'openai-video-proxy':
            body = {'model': model, 'prompt': prompt, **wire['fields']}
            video_url = f'{base_url}/videos' if base_url.endswith('/v1') else f'{base_url}/v1/videos'
            local_image_paths = [_svc.openai_video_proxy_local_image_path(ref) for ref in image_refs]
            has_local_images = any(local_image_paths)
            if has_local_images:
                form_data = {key: value for key, value in body.items()}
                for index, (ref, local_path) in enumerate(zip(image_refs, local_image_paths), start=1):
                    if local_path:
                        continue
                    url = await _svc.openai_video_proxy_public_reference_url(ref)
                    if not url:
                        _raise_unavailable_image_reference(index)
                    existing_images = form_data.get('images')
                    if isinstance(existing_images, list):
                        existing_images.append(url)
                    elif existing_images:
                        form_data['images'] = [existing_images, url]
                    else:
                        form_data['images'] = url
                files = []
                for local_path in local_image_paths:
                    if not local_path:
                        continue
                    with open(local_path, 'rb') as fh:
                        content = fh.read()
                    files.append(('images', (os.path.basename(local_path), content, content_type_for_path(local_path))))
                headers = _svc._main('api_headers')(json_body=False, provider=provider, model=model)

                def post_video_proxy_multipart():
                    with _create_upstream_client(video_url, direct=load_upstream_direct(), timeout=request_timeout) as sync_client:
                        return sync_client.post(video_url, headers=headers, data=form_data, files=files)
                response = await asyncio.to_thread(post_video_proxy_multipart)
            else:
                if image_refs:
                    urls = []
                    for index, ref in enumerate(image_refs, start=1):
                        url = await _svc.openai_video_proxy_public_reference_url(ref)
                        if not url:
                            _raise_unavailable_image_reference(index)
                        urls.append(url)
                    body['images'] = urls
                response = await httpx_request_with_transient_retries(client, 'POST', video_url, attempts=1, headers=_svc._main('api_headers')(provider=provider, model=model), json=body)
        elif image_request_mode == 'openai-responses':
            tool = {'type': 'image_generation'}
            tool['action'] = 'edit' if image_refs else 'generate'
            tool.update(wire['fields'])
            size_instruction = responses_image_size_instruction(size)
            input_text = f'{size_instruction}\n\n{prompt}' if size_instruction else prompt
            content = [{'type': 'input_text', 'text': input_text}]
            force_public_refs = bool(locked_recommended_provider_rule(provider.get('id'), provider.get('name'), base_url))
            for index, ref in enumerate(image_refs, start=1):
                image_url = await _svc.responses_input_image_url(ref, require_public_url=force_public_refs)
                if not image_url:
                    _raise_unavailable_image_reference(index)
                content.append({'type': 'input_image', 'image_url': image_url})
            body = {'model': model, 'input': [{'role': 'user', 'content': content}], 'tools': [tool], 'tool_choice': {'type': 'image_generation'}}
            responses_url = _svc.provider_endpoint_url(provider, 'image_generation_endpoint', '/v1/responses')
            response = await post_openai_responses(client, responses_url, _svc._main('api_headers')(provider=provider, model=model), body)
        elif image_request_mode == 'openai-json':
            # `extra_body` is an OpenAI SDK client-side option that the SDK merges into the top level. Soon ignored a
            # literal `extra_body.image` over raw HTTP and generated as if no reference was sent, so Soon needs
            # top-level fields. Other openai-json providers (Agnes) keep their existing contract.
            top_level_fields = bool(soon_json_url) or urllib.parse.urlsplit(
                str(provider.get('base_url') or '')).netloc.lower() == 'api.soonstudio.ai'
            extra_body = {'response_format': 'url'}
            body = {'model': model, 'prompt': prompt, **wire['size_fields']}
            if top_level_fields:
                body.update(extra_body)
                body['n'] = 1
            else:
                body['extra_body'] = extra_body
            body.update(wire['params'])
            headers_json = _svc._main('api_headers')(provider=provider, model=model)
            json_url = gen_url
            if top_level_fields:
                # Mirrors Soon's official Python example: async submit returns a task id immediately instead of
                # holding one connection for the whole generation (observed 66s), which is easier to drop mid-way.
                headers_json = {**headers_json, 'x-studio-channel-group': 'default', 'x-studio-request-model': model}
                json_url = soon_json_url or gen_url + ('&' if '?' in gen_url else '?') + 'async=true'
            if soon_json_url:
                submit = soon_native_recovery.NativeSubmit(client, provider, model, progress_callback)
            prepared_refs = await _prepare_json_image_references(model, image_refs)

            def build_json_request(refs_list, _body=body, _extra=extra_body, _has_refs=bool(image_refs), _top=top_level_fields):
                sent = dict(_body)
                images = [r.data_url() for r in refs_list] if _has_refs else None
                if _top:
                    if images is not None:
                        sent['image'] = images
                else:
                    eb = dict(_extra)
                    if images is not None:
                        eb['image'] = images
                    sent['extra_body'] = eb
                return client.build_request('POST', json_url, headers=headers_json, json=sent)

            try:
                response, _sent_request = await _budgeted_json_send(client, build_json_request, prepared_refs,
                    _lookup_known_body_limit(gen_url), send_request=send_openai_image_json)
            except httpx.HTTPError as exc:
                if submit and submit.retrievable(error=exc):
                    return await recover_soon_image(type(exc).__name__)
                raise
            if submit and submit.retrievable(response=response):
                return await recover_soon_image(f'HTTP {response.status_code}')
        elif is_apimart:
            fields = wire['fields']
            body = {'model': model, 'prompt': prompt, 'n': 1, 'size': fields['size'],
                    'resolution': fields['resolution'], 'official_fallback': False}
            if 'aspect_ratio' in fields:
                body['aspect_ratio'] = fields['aspect_ratio']
            # #500：基线保留原图字节，未登记的体积上限由真实 413 决定；远程参考图不能压缩。
            headers_json = _svc._main('api_headers')(provider=provider, model=model)
            prepared_refs = await _prepare_json_image_references(model, image_refs)

            def build_apimart_request(refs_list, _body=body, _has_refs=bool(image_refs)):
                sent = dict(_body)
                if _has_refs:
                    sent['image_urls'] = [r.data_url() for r in refs_list]
                return client.build_request('POST', gen_url, headers=headers_json, json=sent)

            response, _sent_request = await _budgeted_json_send(client, build_apimart_request, prepared_refs,
                _lookup_known_body_limit(gen_url), send_request=send_openai_image_json)
        elif image_refs:
            if soon_edit_url:
                submit = soon_native_recovery.NativeSubmit(client, provider, model, progress_callback,
                                                          soon_reference_edit=soon_reference_edit)
            limit = _lookup_known_edit_file_limit(edit_url)
            max_reference_pixels = _seedream_reference_pixel_limit(model)

            def load_edit_files():
                refs = []
                for index, ref in enumerate(image_refs, start=1):
                    path = _svc._main('output_file_from_url')(_generation_reference_value(ref))
                    if not path:
                        _raise_unavailable_image_reference(index)
                    try:
                        # #619: the WebP optimization must not replace an original or capped Seedream copy.
                        optimize = inline_base64 and limit is None and max_reference_pixels is None
                        optimized = _openai_edit_reference_upload(path, True) if optimize else None
                        refs.append(MultipartReference(index - 1, Path(path), content_type_for_path(path),
                                                       optimized=optimized, max_pixels=max_reference_pixels))
                    except OSError:
                        _raise_unavailable_image_reference(index)
                mask = None
                if mask_refs:
                    path = _svc._main('output_file_from_url')(mask_refs[0].get('url', ''))
                    if path:
                        mask = (os.path.basename(path), Path(path), content_type_for_path(path))
                return refs, mask

            async def send_edit_files(uploads):
                # Use a fresh stream and progress denominator for each authorized send.
                with ExitStack() as stack:
                    files = [(field, (name, stack.enter_context(content.open('rb')) if isinstance(content, Path)
                                     else content, mime))
                             for field, (name, content, mime) in uploads]
                    if callable(progress_callback):
                        files = _tracked_edit_uploads(files, report_progress)
                    # multipart 已由 _ProgressUpload 按文件字节报进度，关掉传输层那份，免得两套分母交替跳动。
                    with _image_upload_progress(None):
                        return await post_openai_edits(files)

            key = (edit_url, provider.get('id'), model, size, quality, prompt, inline_base64,
                   tuple(_generation_reference_value(ref) for ref in image_refs + mask_refs))
            def has_edit_output(body):
                if isinstance(body, dict) and extract_task_id(body):
                    return True
                try:
                    return bool(extract_images(body))
                except HTTPException:
                    return False

            budget = multipart_edit_budget(key, load_edit_files, limit,
                                           (prompt, *sensitive_provider_values(provider)), has_edit_output)
            edit_failed_status = None
            edit_failed_text = ''
            try:
                response, contradictory_edit = await budget.send(send_edit_files, record_reference_preparation)
                if submit and submit.retrievable(response=response):
                    return await recover_soon_image(f'HTTP {response.status_code}')
                if response.status_code >= 400:
                    if AGENT_IMAGE_ATTEMPT.get() or response.status_code == 429:
                        error = response_failure(response, uncertain=contradictory_edit)
                        if contradictory_edit:
                            error.submission_unknown = True
                        raise error
                    edit_failed_status = response.status_code
                    edit_failed_text = response.text[:500]
                    response = None
            except httpx.HTTPError as exc:
                if submit and submit.retrievable(error=exc):
                    return await recover_soon_image(type(exc).__name__)
                if AGENT_IMAGE_ATTEMPT.get():
                    raise
                edit_failed_status = -1
                edit_failed_text = str(exc)
                response = None
            if response is None:
                # A failed edit may already be charged; changing endpoint is still a resubmission.
                error = HTTPException(status_code=502, detail=f'图片编辑接口调用失败：{edit_failed_text[:300] or edit_failed_status}。已停止自动重发，请先核对服务商任务与用量。')
                if contradictory_edit:
                    error.submission_unknown = True
                raise error
        else:
            if is_gpt2 and not mask_refs:
                body = {'model': model, 'prompt': prompt, **wire['fields']}
            else:
                body = {'model': model, 'prompt': prompt, **wire['size_fields'], 'response_format': 'url', 'n': 1}
                body.update(wire['params'])
                body.update(wire['quality_fields'])
            headers = _svc._main('api_headers')(provider=provider, model=model)
            if soon_json_url:
                # 同一 generations 路径也支持不带 async 参数的普通请求；保持原始 URL 和正文。
                submit = soon_native_recovery.NativeSubmit(client, provider, model, progress_callback)
                try:
                    response = await send_openai_image_json(client.build_request('POST', gen_url, headers=headers, json=body))
                except httpx.HTTPError as exc:
                    if submit.retrievable(error=exc):
                        return await recover_soon_image(type(exc).__name__)
                    raise
                if submit.retrievable(response=response):
                    return await recover_soon_image(f'HTTP {response.status_code}')
            else:
                with openai_image_submit_boundary(prompt, provider):
                    response = await client.post(gen_url, headers=headers, json=body)
        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            error = response_failure(response, uncertain=contradictory_edit)
            if contradictory_edit:
                error.submission_unknown = True
            if not AGENT_IMAGE_ATTEMPT.get():
                resp_text = (exc.response.text or '')[:800]
                provider_name = provider.get('name') or provider['id']
                error.detail = f'{provider_name} 图片接口错误（HTTP {exc.response.status_code}）：{resp_text or exc.response.reason_phrase}'
            raise error from exc
        try:
            raw = _image_response_json(response)
        except Exception as exc:
            resp_text = (response.text or '')[:800]
            provider_name = provider.get('name') or provider['id']
            if is_fhl_provider(provider) and '_worker_keepalive' in resp_text:
                raise HTTPException(status_code=502, detail=f'{provider_name} 图片接口返回了未完成的 keepalive 响应，未返回图片数据。请重试或降低尺寸；响应片段：{resp_text[:200]}') from exc
            raise HTTPException(status_code=502, detail=f'{provider_name} 图片接口返回非 JSON 响应（状态 {response.status_code}）：{resp_text}') from exc
        try:
            image = _extract_generation_image(raw, response)
            return (_with_soon_reference_nb3_format(image, model, image_parameters, soon_reference_edit), raw)
        except HTTPException as exc:
            if image_request_mode == 'openai-responses':
                fallback_image = responses_output_text_image(raw)
                if fallback_image:
                    return (fallback_image, raw)
                try:
                    logger.warning(f'RS 响应中没有图片，原始返回（截断）：{json.dumps(raw, ensure_ascii=False)[:800]}')
                except Exception:
                    pass
                raise HTTPException(status_code=502, detail=responses_no_image_detail(raw) or exc.detail)
            task_id = extract_task_id(raw)
            if not task_id:
                if AGENT_IMAGE_ATTEMPT.get() and isinstance(raw, dict) and raw.get('error'):
                    error = response_failure(response, uncertain=contradictory_edit)
                    if contradictory_edit:
                        error.submission_unknown = True
                    raise error from exc
                if contradictory_edit:
                    exc.submission_unknown = True
                raise
        mark_accepted()
        try:
            if checkpoint := IMAGE_POLL_RECEIPT.get():
                await checkpoint(task_id, provider, model, **({'soon_reference_edit': True} if soon_reference_edit else {}))
            task_result = await wait_for_image_task(client, task_id, provider, model=model)
            # The poll response may omit the submission id; retrieval must retain its original identity (#493).
            if isinstance(task_result, dict) and not extract_task_id(task_result):
                task_result = {**task_result, 'task_id': task_id}
            image = _with_soon_reference_nb3_format(extract_image(task_result), model, image_parameters, soon_reference_edit)
            return image, task_result
        except Exception as exc:
            if isinstance(exc, HTTPException) or AGENT_IMAGE_ATTEMPT.get():
                setattr(exc, 'upstream_task_id', task_id)
            raise

_GENERATION_DOWNLOAD_MAX_BYTES = 1024 * 1024 * 1024
_GENERATION_DOWNLOAD_CHUNK_BYTES = 1024 * 1024
_GENERATION_DOWNLOAD_MIN_PARALLEL = 2 * 1024 * 1024
_GENERATION_DOWNLOAD_MAX_WORKERS = 6


async def _download_generation_asset(value: str, temporary_path: Path, timeout: httpx.Timeout, *, https_only=False) -> None:
    """Keep the first full response unless safe, representation-bound ranges are proven."""
    from app.services import download_route
    from app.services.image_transport import shared_tls_context
    resolve_target = download_route.https_only(ensure_public_generation_target) if https_only else ensure_public_generation_target
    # Awaited before the direct route starts so a cold CA build never counts as a stalled download.
    verify = await shared_tls_context(trust_env=False)

    async def fetch(resolve, **route):
        async with _create_image_transport_client(client_factory=httpx.AsyncClient, phase_tag='download', max_upload_retries=0, timeout=timeout, follow_redirects=False, trust_env=False, verify=verify, **route) as client:
            current_url = value
            for redirect_count in range(6):
                request_url, request_headers, request_extensions = await resolve(current_url)
                download_route.request_started()
                async with client.stream('GET', request_url, headers=request_headers, extensions=request_extensions) as response:
                    if response.status_code in {301, 302, 303, 307, 308}:
                        location = response.headers.get('location')
                        if not location or redirect_count >= 5:
                            raise ProjectStoreError('在线模型返回的图片地址重定向过多')
                        current_url = urllib.parse.urljoin(current_url, location)
                        continue
                    response.raise_for_status()
                    if response.status_code != 200:
                        raise ProjectStoreError('在线模型返回了非完整图片响应')
                    content_length = response.headers.get('content-length', '')
                    total = int(content_length) if content_length.isdigit() else 0
                    if total > _GENERATION_DOWNLOAD_MAX_BYTES:
                        raise ProjectStoreError('在线模型返回的图片超过 1GB 限制')
                    if total:
                        download_route.expect(total)
                    validator = response.headers.get('etag', '')
                    # Weak/date validators cannot prove independently fetched bytes are one representation (#493).
                    strong = bool(re.fullmatch(r'"[\x21\x23-\x7e\x80-\xff]*"', validator))
                    identity = response.headers.get('content-encoding', 'identity').lower() == 'identity'
                    if (total >= _GENERATION_DOWNLOAD_MIN_PARALLEL and identity and strong
                            and response.headers.get('accept-ranges', '').strip().lower() == 'bytes'):
                        break
                    received = 0
                    with temporary_path.open('wb') as handle:
                        # Unbuffered chunks: the direct-route probe must see bytes as they arrive (#682).
                        async for chunk in response.aiter_bytes():
                            received += len(chunk)
                            download_route.received(len(chunk))
                            if received > _GENERATION_DOWNLOAD_MAX_BYTES:
                                raise ProjectStoreError('在线模型返回的图片超过 1GB 限制')
                            handle.write(chunk)
                    if identity and content_length.isdigit() and received != total:
                        raise ProjectStoreError('在线模型返回的图片下载不完整')
                    return
            else:
                raise ProjectStoreError('在线模型返回的图片地址重定向过多')
            await _parallel_range_download(client, request_url, request_headers, request_extensions, temporary_path, total, validator=validator)

    try:
        await download_route.direct_then_proxy(
            value, lambda: fetch(resolve_target),
            lambda proxy: fetch(download_route.proxied(resolve_target), proxy=proxy))
    except BaseException:
        try:
            temporary_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


async def _parallel_range_download(client: httpx.AsyncClient, request_url: str, request_headers: Dict[str, str], request_extensions: Dict[str, Any], temporary_path: Path, total: int, validator: str = '') -> None:
    """Bound memory to one worker window and reject mixed/ambiguous representations."""
    from app.services import download_route
    if total <= 0 or total > _GENERATION_DOWNLOAD_MAX_BYTES:
        raise ProjectStoreError('在线模型返回的图片大小无效或超过 1GB 限制')
    if not re.fullmatch(r'"[\x21\x23-\x7e\x80-\xff]*"', validator):
        raise ProjectStoreError('在线模型返回的图片缺少可靠的分段版本标识')

    def verify_identity(response):
        if (response.headers.get('etag') != validator
                or response.headers.get('content-encoding', 'identity').lower() != 'identity'):
            raise ProjectStoreError('在线模型返回的图片版本已变化或无法验证')

    async def fetch_chunk(start, end):
        headers = {**request_headers, 'Accept-Encoding': 'identity', 'Range': f'bytes={start}-{end}', 'If-Range': validator}
        async with client.stream('GET', request_url, headers=headers, extensions=request_extensions) as response:
            response.raise_for_status()
            verify_identity(response)
            if response.status_code == 200:
                if response.headers.get('content-length') != str(total):
                    raise ProjectStoreError('在线模型返回的图片大小已变化')
                return None
            match = re.fullmatch(r'bytes (\d+)-(\d+)/(\d+)', response.headers.get('content-range', ''))
            if response.status_code != 206 or not match or tuple(map(int, match.groups())) != (start, end, total):
                raise ProjectStoreError('在线模型返回了无效的图片分段范围')
            expected = end - start + 1
            length = response.headers.get('content-length')
            if length is not None and length != str(expected):
                raise ProjectStoreError('在线模型返回的图片分块大小无效')
            content = bytearray()
            async for part in response.aiter_bytes():
                download_route.received(len(part))
                if len(content) + len(part) > expected:
                    raise ProjectStoreError('在线模型返回的图片分块大小无效')
                content.extend(part)
            if len(content) != expected:
                raise ProjectStoreError('在线模型返回的图片分块下载不完整')
            return content

    fallback = False
    with temporary_path.open('wb') as handle:
        offsets = [0, *range(_GENERATION_DOWNLOAD_CHUNK_BYTES, total, _GENERATION_DOWNLOAD_CHUNK_BYTES * _GENERATION_DOWNLOAD_MAX_WORKERS)]
        for offset in offsets:
            # Probe one chunk before launching parallel work against a possibly non-range CDN.
            window = _GENERATION_DOWNLOAD_CHUNK_BYTES * (1 if offset == 0 else _GENERATION_DOWNLOAD_MAX_WORKERS)
            ranges = [(start, min(start + _GENERATION_DOWNLOAD_CHUNK_BYTES - 1, total - 1))
                      for start in range(offset, min(total, offset + window), _GENERATION_DOWNLOAD_CHUNK_BYTES)]
            tasks = [asyncio.create_task(fetch_chunk(start, end)) for start, end in ranges]
            try:
                chunks = await asyncio.gather(*tasks)
            finally:
                # gather does not cancel siblings on failure; no writes/reads may outlive temp cleanup.
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
            if any(chunk is None for chunk in chunks):
                fallback = True
                break
            for chunk in chunks:
                handle.write(chunk)
            del chunks
    if not fallback:
        return
    # Ignored Range is legitimate only for the same proven representation. Never mix its body with chunks.
    headers = {**request_headers, 'Accept-Encoding': 'identity', 'If-Match': validator}
    async with client.stream('GET', request_url, headers=headers, extensions=request_extensions) as response:
        response.raise_for_status()
        verify_identity(response)
        if response.status_code != 200 or response.headers.get('content-length') != str(total):
            raise ProjectStoreError('在线模型返回的完整图片响应无法验证')
        received = 0
        with temporary_path.open('wb') as handle:
            async for chunk in response.aiter_bytes():
                received += len(chunk)
                download_route.received(len(chunk))
                if received > total:
                    raise ProjectStoreError('在线模型返回的图片大小已变化')
                handle.write(chunk)
        if received != total:
            raise ProjectStoreError('在线模型返回的图片下载不完整')


async def archive_project_generated_image(project_id: str, image_data: Dict[str, Any], index: int, *, bound_store=None) -> Dict[str, Any]:
    kind = str(image_data.get('type') or 'url')
    mime_type = str(image_data.get('mime_type') or 'image/png')
    filename = generated_image_filename(index, mime_type)
    source_info = {'type': 'online_generation', 'name': filename, 'lifecycle': 'transient'}
    width = height = 0
    if kind == 'b64':
        try:
            encoded = str(image_data.get('value') or '').strip()
            started = time.perf_counter()
            content = await asyncio.to_thread(base64.b64decode, encoded + '=' * (-len(encoded) % 4), validate=True)
            _record_current_image_decode('base64', (time.perf_counter() - started) * 1000, len(content))
        except (ValueError, TypeError) as exc:
            raise ProjectStoreError('在线模型返回了无效的图片数据') from exc
        started = time.perf_counter()
        # Full decoding validates the original before import; a single 8K JPEG can block the loop for >200 ms.
        width, height, mime_type = await asyncio.to_thread(validate_generated_image, BytesIO(content))
        _record_current_image_decode('image', (time.perf_counter() - started) * 1000, len(content))
        # #722：透明检测要解码整张图（4K RGBA 约 130 ms），不能占着事件循环。
        has_alpha = await asyncio.to_thread(generated_image_has_alpha, BytesIO(content))
        filename = generated_image_filename(index, mime_type)
        record = await asyncio.to_thread(_svc._main('project_store_call'), 'import_media', project_id, content, filename, mime_type, {**source_info, 'name': filename})
    else:
        value = str(image_data.get('value') or '').strip()
        local_path = None if bound_store is not None else _svc._main('output_file_from_url')(value)
        if local_path:
            width, height, mime_type = await asyncio.to_thread(validate_generated_image, local_path)
            has_alpha = await asyncio.to_thread(generated_image_has_alpha, local_path)
            filename = generated_image_filename(index, mime_type)
            record = await asyncio.to_thread(_svc._main('project_store_call'), 'import_media_file', project_id, local_path, filename, mime_type, {**source_info, 'name': filename, 'locator': value})
        elif value.startswith(('http://', 'https://')):
            # read 只兜底完全断流；涓流由直连进展探针改走代理或判定过慢（#682）。
            timeout = httpx.Timeout(connect=20.0, read=90.0, write=60.0, pool=20.0)
            descriptor, temporary_name = tempfile.mkstemp(prefix='firefly-generated-', suffix='.tmp')
            os.close(descriptor)
            temporary_path = Path(temporary_name)
            try:
                download_attempts = max(1, int(os.environ.get('FIREFLY_GENERATION_DOWNLOAD_RETRY_ATTEMPTS', '3') or '3'))
                for attempt in range(download_attempts):
                    try:
                        await _download_generation_asset(value, temporary_path, timeout,
                                                         **({'https_only': True} if image_data.get('https_only') else {}))
                        break
                    except ProjectStoreError as exc:
                        from app.services.download_route import DownloadTooSlow
                        # Another direct attempt would stall for the same window again (#682).
                        if attempt + 1 >= download_attempts or isinstance(exc, DownloadTooSlow):
                            raise
                        log_net_error(f'在线生图结果下载失败，重试 attempt={attempt + 1}', sys.exc_info()[1])
                        await asyncio.sleep(min(8.0, 1.5 * (attempt + 1)))
                # #722：finally 会删这个临时文件。取消时要等线程放开文件再走到那里，Windows 删不掉打开着的文件。
                width, height, mime_type = await run_blocking_to_completion(validate_generated_image, temporary_path)
                has_alpha = await run_blocking_to_completion(generated_image_has_alpha, temporary_path)
                filename = generated_image_filename(index, mime_type)
                if bound_store is not None:
                    # A library switch during a signed download must not redirect the import or persist its URL.
                    record = await run_blocking_to_completion(bound_store.import_media_file, project_id, temporary_path,
                                                              filename, mime_type, {**source_info, 'name': filename})
                else:
                    record = await asyncio.to_thread(_svc._main('project_store_call'), 'import_media_file', project_id, temporary_path, filename, mime_type, {**source_info, 'name': filename, 'locator': value})
            finally:
                temporary_path.unlink(missing_ok=True)
        else:
            raise ProjectStoreError('在线模型没有返回可归档的图片')
    store = bound_store or _svc._main('FIREFLY_PROJECT_STORE')
    await asyncio.to_thread(store.prewarm_project_cover, project_id, record['asset_id'])
    output = {'asset_id': record['asset_id'], 'kind': 'image', 'name': record.get('name') or filename,
              'natural_w': width, 'natural_h': height,
              **validated_image_format_metadata(image_data.get('requested_format'), mime_type)}
    # #703：只在有 alpha 时写键，不透明结果的记录与改动前完全一致。
    return {**output, 'has_alpha': True} if has_alpha else output

async def archive_project_generated_video(project_id: str, video_data: Dict[str, Any], index: int, *, store_io=asyncio.to_thread, source_locator=None) -> Dict[str, Any]:
    """Verify and atomically archive one online-video result as project media."""
    kind = str(video_data.get('type') or 'url')
    declared_mime = str(video_data.get('mime_type') or 'video/mp4')
    filename = f'generated-{index + 1}.mp4'
    source_info = {'type': 'online_generation', 'name': filename, 'lifecycle': 'transient'}
    record = None
    verified_mime = declared_mime
    if kind == 'b64':
        try:
            content = await asyncio.to_thread(base64.b64decode, str(video_data.get('value') or ''), validate=True)
        except (ValueError, TypeError) as exc:
            raise ProjectStoreError('在线模型返回了无效的视频数据') from exc
        if len(content) > _svc._main('PROJECT_GENERATED_VIDEO_MAX_BYTES'):
            raise ProjectStoreError('在线模型返回的视频超过 1GB 限制')
        _width, _height, verified_mime = await asyncio.to_thread(validate_generated_video, BytesIO(content))
        suffix = mimetypes.guess_extension(verified_mime) or '.mp4'
        filename = f'generated-{index + 1}{suffix}'
        source_info['name'] = filename
        record = await store_io(_svc._main('project_store_call'), 'import_media', project_id, content, filename, verified_mime, source_info)
    else:
        value = str(video_data.get('value') or '').strip()
        local_path = _svc._main('output_file_from_url')(value)
        if local_path:
            _width, _height, verified_mime = await asyncio.to_thread(validate_generated_video, local_path)
            suffix = mimetypes.guess_extension(verified_mime) or '.mp4'
            filename = f'generated-{index + 1}{suffix}'
            record = await store_io(_svc._main('project_store_call'), 'import_media_file', project_id, local_path, filename, verified_mime, {**source_info, 'name': filename, 'locator': source_locator or value})
        elif not source_locator and value.startswith(('http://', 'https://')):
            descriptor, temporary_name = tempfile.mkstemp(prefix='firefly-generated-video-', suffix='.tmp')
            os.close(descriptor)
            temporary_path = Path(temporary_name)
            try:
                total = 0
                current_url = value
                timeout = httpx.Timeout(connect=20.0, read=300.0, write=60.0, pool=20.0)
                from app.services.image_transport import shared_tls_context
                verify = await shared_tls_context(trust_env=False)
                async with httpx.AsyncClient(timeout=timeout, follow_redirects=False, trust_env=False, verify=verify) as client:
                    for redirect_count in range(6):
                        request_url, request_headers, request_extensions = await ensure_public_generation_target(current_url, '视频')
                        async with client.stream('GET', request_url, headers=request_headers, extensions=request_extensions) as response:
                            if response.status_code in {301, 302, 303, 307, 308}:
                                location = response.headers.get('location')
                                if not location or redirect_count >= 5:
                                    raise ProjectStoreError('在线模型返回的视频地址重定向过多')
                                current_url = urllib.parse.urljoin(current_url, location)
                                continue
                            response.raise_for_status()
                            with temporary_path.open('wb') as handle:
                                async for chunk in response.aiter_bytes(1024 * 1024):
                                    total += len(chunk)
                                    if total > _svc._main('PROJECT_GENERATED_VIDEO_MAX_BYTES'):
                                        raise ProjectStoreError('在线模型返回的视频超过 1GB 限制')
                                    handle.write(chunk)
                            break
                    else:
                        raise ProjectStoreError('在线模型返回的视频地址重定向过多')
                # 取消时也要等校验线程关掉文件，Windows 不能删除仍在读取的临时文件。
                _width, _height, verified_mime = await run_blocking_to_completion(validate_generated_video, temporary_path)
                suffix = mimetypes.guess_extension(verified_mime) or '.mp4'
                filename = f'generated-{index + 1}{suffix}'
                record = await store_io(_svc._main('project_store_call'), 'import_media_file', project_id, temporary_path, filename, verified_mime, {**source_info, 'name': filename, 'locator': value})
            finally:
                temporary_path.unlink(missing_ok=True)
        else:
            raise ProjectStoreError('在线模型没有返回可归档的视频')
    return {'asset_id': record['asset_id'], 'kind': 'video', 'name': record.get('name') or filename, 'mime_type': record.get('mime_type') or verified_mime}

async def run_project_image_task(task_id: str, project_id: str, payload: ProjectImageGenerationRequest, request_snapshot: ImageGenerationRequest, route, registered_revision: int):
    started_at = _svc._main('now_ms')()
    generated_items = []
    preexisting_asset_ids = set()
    with CANVAS_TASK_LOCK:
        CANVAS_TASKS[task_id]['status'] = 'running'
        CANVAS_TASKS[task_id]['updated_at'] = time.time()
    try:
        preexisting_asset_ids = {item.get('asset_id') for item in await asyncio.to_thread(_svc._main('project_store_call'), 'list_media', project_id) if item.get('asset_id')}
        references = await asyncio.to_thread(_svc.project_image_references, project_id, payload.reference_asset_ids)
        executed_prompt = apply_angle_preset(payload.prompt, payload.angle_preset)
        image_parameters = {'width': request_snapshot.width, 'height': request_snapshot.height, 'aspect_ratio': request_snapshot.aspect_ratio, 'resolution': request_snapshot.resolution, 'media_type': request_snapshot.media_type}
        scope_token = PROJECT_MEDIA_ADAPTER_PROJECT.set(project_id)
        progress_history_id = f'generation-{uuid.uuid4().hex}'
        try:
            for _ in range(payload.n):
                image_data, raw = await _svc._main('generate_ai_image')(executed_prompt, payload.size, payload.quality, route.model, references, route.provider_id, preserve_model=True, image_parameters=image_parameters)
                try:
                    candidates = extract_images(raw) if isinstance(raw, dict) else []
                except HTTPException:
                    candidates = []
                if not candidates:
                    candidates = [image_data]
                for candidate in candidates:
                    item = await archive_project_generated_image(project_id, candidate, len(generated_items))
                    generated_items.append(item)
                    # 逐张增量写回：生成一张就落到画布一张，避免全部生成完才一次性写入。
                    # 增量记录沿用同一 history id，最终 succeeded 记录会覆盖它。
                    progress_timestamp = _svc._main('now_ms')()
                    progress_record = {
                        'id': progress_history_id,
                        'type': 'online-image',
                        'status': 'running',
                        'prompt': payload.prompt,
                        'executed_prompt': executed_prompt,
                        'angle_preset': payload.angle_preset,
                        'created_at': started_at,
                        'createdAt': started_at,
                        'completed_at': progress_timestamp,
                        'runMs': max(0, progress_timestamp - started_at),
                        'routing_mode': payload.routing_mode,
                        'requested_provider_id': payload.provider_id,
                        'requested_model': payload.model,
                        'actual_provider_id': route.provider_id,
                        'actual_provider_name': route.provider_name,
                        'actual_model': route.model,
                        'model': route.model,
                        'route_reason': route.reason,
                        'params': request_snapshot.to_dict(),
                        'outputs': [{'asset_id': produced['asset_id'], 'kind': 'image'} for produced in generated_items],
                        'result_node_id': payload.result_node_id,
                    }
                    progress_canvas = await asyncio.to_thread(_svc._main('project_store_call'), 'complete_image_generation', project_id, payload.result_node_id, [item], progress_record, task_id=task_id, partial=True)
                    await asyncio.to_thread(_svc._main('project_store_call'), 'flush', project_id)
                    await _svc._main('manager').broadcast_canvas_updated(project_id, int(progress_canvas.get('updated_at') or progress_timestamp))
        finally:
            PROJECT_MEDIA_ADAPTER_PROJECT.reset(scope_token)
        if not generated_items:
            raise ProjectStoreError('在线模型没有返回图片')
        timestamp = _svc._main('now_ms')()
        history_record = {'id': progress_history_id, 'type': 'online-image', 'status': 'succeeded', 'prompt': payload.prompt, 'executed_prompt': executed_prompt, 'angle_preset': payload.angle_preset, 'created_at': started_at, 'createdAt': started_at, 'completed_at': timestamp, 'runMs': max(0, timestamp - started_at), 'routing_mode': payload.routing_mode, 'requested_provider_id': payload.provider_id, 'requested_model': payload.model, 'actual_provider_id': route.provider_id, 'actual_provider_name': route.provider_name, 'actual_model': route.model, 'model': route.model, 'route_reason': route.reason, 'params': request_snapshot.to_dict(), 'outputs': [{'asset_id': item['asset_id'], 'kind': 'image'} for item in generated_items], 'result_node_id': payload.result_node_id}
        canvas = await asyncio.to_thread(_svc._main('project_store_call'), 'complete_image_generation', project_id, payload.result_node_id, generated_items, history_record, task_id=task_id)
        await asyncio.to_thread(_svc._main('project_store_call'), 'flush', project_id)
        base = f"/api/project-library/{urllib.parse.quote(project_id, safe='')}/media/"
        image_items = [{**item, 'url': base + urllib.parse.quote(item['asset_id'], safe='')} for item in generated_items]
        result = {'prompt': payload.prompt, 'executed_prompt': executed_prompt, 'images': [item['url'] for item in image_items], 'image_items': image_items, 'provider_id': route.provider_id, 'provider_name': route.provider_name, 'model': route.model, 'route': route.to_dict(), 'history_id': history_record['id'], 'history_recorded': True, 'history_record': history_record, 'project_id': project_id, 'project_revision': canvas['revision'], 'registered_revision': registered_revision, 'result_node_id': payload.result_node_id, 'final_node': next((item for item in canvas.get('nodes') or [] if item.get('id') == payload.result_node_id), None)}
        with CANVAS_TASK_LOCK:
            CANVAS_TASKS[task_id].update({'status': 'succeeded', 'result': result, 'error': '', 'updated_at': time.time()})
        await _svc.cleanup_project_generation_orphans(project_id)
        await _svc._main('manager').broadcast_canvas_updated(project_id, int(canvas.get('updated_at') or _svc._main('now_ms')()))
    except Exception as exc:
        detail = getattr(exc, 'detail', None) or str(exc)
        failure_time = _svc._main('now_ms')()
        failure_result = None
        failure_record = {'id': f'generation-{uuid.uuid4().hex}', 'type': 'online-image', 'status': 'failed', 'prompt': payload.prompt, 'executed_prompt': apply_angle_preset(payload.prompt, payload.angle_preset), 'angle_preset': payload.angle_preset, 'created_at': started_at, 'createdAt': started_at, 'completed_at': failure_time, 'runMs': max(0, failure_time - started_at), 'routing_mode': payload.routing_mode, 'requested_provider_id': payload.provider_id, 'requested_model': payload.model, 'actual_provider_id': route.provider_id, 'actual_provider_name': route.provider_name, 'actual_model': route.model, 'model': route.model, 'route_reason': route.reason, 'params': request_snapshot.to_dict(), 'outputs': [], 'result_node_id': payload.result_node_id, 'error': str(detail)}
        try:
            failed_canvas = await asyncio.to_thread(_svc._main('project_store_call'), 'fail_image_generation', project_id, payload.result_node_id, task_id, failure_record)
            await asyncio.to_thread(_svc._main('project_store_call'), 'flush', project_id)
            await _svc._main('manager').broadcast_canvas_updated(project_id, int(failed_canvas.get('updated_at') or failure_time))
            failure_result = {'history_recorded': True, 'history_record': failure_record, 'project_id': project_id, 'project_revision': failed_canvas['revision'], 'registered_revision': registered_revision, 'result_node_id': payload.result_node_id, 'final_node': next((item for item in failed_canvas.get('nodes') or [] if item.get('id') == payload.result_node_id), None)}
        except Exception:
            pass
        with CANVAS_TASK_LOCK:
            orphan_ids = PROJECT_IMAGE_GENERATION_ORPHANS.setdefault(project_id, set())
            orphan_ids.update((item.get('asset_id') for item in generated_items if item.get('asset_id') and item.get('asset_id') not in preexisting_asset_ids))
            CANVAS_TASKS[task_id].update({'status': 'failed', 'error': str(detail), 'status_code': getattr(exc, 'status_code', 500), 'result': failure_result, 'updated_at': time.time()})
        await _svc.cleanup_project_generation_orphans(project_id)

async def run_project_video_task(task_id: str, project_id: str, payload: ProjectVideoGenerationRequest, request_snapshot: VideoGenerationRequest, route, registered_revision: int, references: Optional[List[Dict[str, Any]]]=None, provider: Optional[Mapping[str, Any]]=None):
    started_at = _svc._main('now_ms')()
    generated_items = []
    preexisting_asset_ids = set()
    with CANVAS_TASK_LOCK:
        CANVAS_TASKS[task_id]['status'] = 'running'
        CANVAS_TASKS[task_id]['updated_at'] = time.time()
    try:
        preexisting_asset_ids = {item.get('asset_id') for item in await asyncio.to_thread(_svc._main('project_store_call'), 'list_media', project_id) if item.get('asset_id')}
        references = copy.deepcopy(references) if references is not None else await asyncio.to_thread(project_video_all_references, project_id, payload)
        candidates, raw = await _svc._main('execute_project_video_generation')(project_id, request_snapshot, route, references, provider)
        for candidate in candidates:
            generated_items.append(await archive_project_generated_video(project_id, candidate, len(generated_items)))
        if not generated_items:
            raise ProjectStoreError('在线模型没有返回视频')
        completed_at = _svc._main('now_ms')()
        history_record = {'id': f'generation-{uuid.uuid4().hex}', 'type': 'online-video', 'status': 'succeeded', 'prompt': payload.prompt, 'executed_prompt': payload.prompt, 'created_at': started_at, 'createdAt': started_at, 'completed_at': completed_at, 'runMs': max(0, completed_at - started_at), 'routing_mode': payload.routing_mode, 'requested_provider_id': payload.provider_id, 'requested_model': payload.model, 'actual_provider_id': route.provider_id, 'actual_provider_name': route.provider_name, 'actual_model': route.model, 'model': route.model, 'route_reason': route.reason, 'params': request_snapshot.to_dict(), 'references': [{'asset_id': item['asset_id'], 'kind': item['kind']} for item in references], 'outputs': [{'asset_id': item['asset_id'], 'kind': 'video'} for item in generated_items], 'result_node_id': payload.result_node_id}
        canvas = await asyncio.to_thread(_svc._main('project_store_call'), 'complete_media_generation', project_id, payload.result_node_id, generated_items, history_record, media_kind='video')
        await asyncio.to_thread(_svc._main('project_store_call'), 'flush', project_id)
        base = f"/api/project-library/{urllib.parse.quote(project_id, safe='')}/media/"
        video_items = [{**item, 'url': base + urllib.parse.quote(item['asset_id'], safe='')} for item in generated_items]
        result = {'prompt': payload.prompt, 'videos': [item['url'] for item in video_items], 'video_items': video_items, 'media_items': video_items, 'provider_id': route.provider_id, 'provider_name': route.provider_name, 'model': route.model, 'route': route.to_dict(), 'history_id': history_record['id'], 'history_recorded': True, 'history_record': history_record, 'project_id': project_id, 'project_revision': canvas['revision'], 'registered_revision': registered_revision, 'result_node_id': payload.result_node_id, 'final_node': next((item for item in canvas.get('nodes') or [] if item.get('id') == payload.result_node_id), None), 'raw': raw if isinstance(raw, dict) else {}}
        with CANVAS_TASK_LOCK:
            CANVAS_TASKS[task_id].update({'status': 'succeeded', 'result': result, 'error': '', 'updated_at': time.time()})
        await _svc.cleanup_project_generation_orphans(project_id)
        await _svc._main('manager').broadcast_canvas_updated(project_id, int(canvas.get('updated_at') or completed_at))
    except Exception as exc:
        detail = getattr(exc, 'detail', None) or str(exc)
        failure_time = _svc._main('now_ms')()
        failure_record = {'id': f'generation-{uuid.uuid4().hex}', 'type': 'online-video', 'status': 'failed', 'prompt': payload.prompt, 'executed_prompt': payload.prompt, 'created_at': started_at, 'createdAt': started_at, 'completed_at': failure_time, 'runMs': max(0, failure_time - started_at), 'routing_mode': payload.routing_mode, 'requested_provider_id': payload.provider_id, 'requested_model': payload.model, 'actual_provider_id': route.provider_id, 'actual_provider_name': route.provider_name, 'actual_model': route.model, 'model': route.model, 'route_reason': route.reason, 'params': request_snapshot.to_dict(), 'outputs': [], 'result_node_id': payload.result_node_id, 'error': str(detail)}
        failure_result = None
        try:
            failed_canvas = await asyncio.to_thread(_svc._main('project_store_call'), 'fail_media_generation', project_id, payload.result_node_id, task_id, failure_record)
            await asyncio.to_thread(_svc._main('project_store_call'), 'flush', project_id)
            await _svc._main('manager').broadcast_canvas_updated(project_id, int(failed_canvas.get('updated_at') or failure_time))
            failure_result = {'history_recorded': True, 'history_record': failure_record, 'project_id': project_id, 'project_revision': failed_canvas['revision'], 'registered_revision': registered_revision, 'result_node_id': payload.result_node_id, 'final_node': next((item for item in failed_canvas.get('nodes') or [] if item.get('id') == payload.result_node_id), None)}
        except Exception:
            pass
        with CANVAS_TASK_LOCK:
            orphan_ids = PROJECT_VIDEO_GENERATION_ORPHANS.setdefault(project_id, set())
            orphan_ids.update((item.get('asset_id') for item in generated_items if item.get('asset_id') and item.get('asset_id') not in preexisting_asset_ids))
            CANVAS_TASKS[task_id].update({'status': 'failed', 'error': str(detail), 'status_code': getattr(exc, 'status_code', 500), 'result': failure_result, 'updated_at': time.time()})
        await _svc.cleanup_project_generation_orphans(project_id)

async def run_canvas_image_task(task_id: str, payload: OnlineImageRequest):
    with CANVAS_TASK_LOCK:
        if task_id in CANVAS_TASKS:
            CANVAS_TASKS[task_id]['status'] = 'running'
            CANVAS_TASKS[task_id]['updated_at'] = time.time()
    try:
        result = await _svc.build_online_image_result(payload)
        with CANVAS_TASK_LOCK:
            CANVAS_TASKS[task_id].update({'status': 'succeeded', 'result': result, 'error': '', 'updated_at': time.time()})
    except Exception as exc:
        detail = getattr(exc, 'detail', None) or str(exc)
        status_code = getattr(exc, 'status_code', 500)
        upstream_task_id = getattr(exc, 'upstream_task_id', '') or extract_task_id_from_text(detail)
        with CANVAS_TASK_LOCK:
            CANVAS_TASKS[task_id].update({'status': 'failed', 'error': str(detail), 'status_code': status_code, 'upstream_task_id': upstream_task_id, 'updated_at': time.time()})

def _video_receipt_binding(provider, model, submit_url, poll_urls):
    target = [provider['id'], provider_protocol(provider), model, submit_url, list(poll_urls)]
    return hashlib.sha256(json.dumps(target, separators=(',', ':')).encode()).hexdigest()


def _video_poll_urls(provider, base_url, task_id, submit_url):
    task_id = str(task_id or '')
    if task_id in {'', '.', '..'} or re.search(r'[\x00-\x1f\x7f-\x9f]', task_id):
        raise ValueError('无法安全查询该服务商任务 ID')
    try:
        encoded_id = urllib.parse.quote(task_id, safe='')
    except UnicodeEncodeError as exc:
        raise ValueError('无法安全查询该服务商任务 ID') from exc
    # Agnes and Lingjing already encode their opaque IDs for each URL component.
    if not (is_agnes_provider(provider) or is_lingjing_provider(provider)):
        task_id = encoded_id
    return video_task_url_candidates(provider, base_url, task_id, submit_url)


def resolve_video_recovery_target(provider, provider_task, model):
    """Resolve polling only from the original provider's current settings."""
    task_id = str(provider_task.get('task_id') or '')
    base_url = _svc.video_api_root(provider)
    for submit_url in _svc.video_submit_url_candidates(provider, base_url, model):
        try:
            poll_urls = _video_poll_urls(provider, base_url, task_id, submit_url)
        except ValueError as exc:
            raise ProjectStoreError(str(exc)) from exc
        if 'binding' in provider_task:
            if provider_task['binding'] != _video_receipt_binding(provider, model, submit_url, poll_urls):
                # A pre-encoding binding proves the candidate, but never supplies a GET target.
                legacy_urls = video_task_url_candidates(provider, base_url, task_id, submit_url)
                if provider_task['binding'] != _video_receipt_binding(provider, model, submit_url, legacy_urls):
                    continue
        elif (provider_task.get('task_url') != submit_url
              and provider_task.get('legacy_submit_digest') != hashlib.sha256(submit_url.encode()).hexdigest()):
            # Old receipts can prove equality to a configured candidate, not nominate a destination.
            continue
        targets = [urllib.parse.urlsplit(url) for url in (submit_url, *poll_urls)]
        if all(url.scheme in {'http', 'https'} and url.hostname and url.username is None
               and not url.fragment for url in targets):
            return submit_url, poll_urls
    raise ProjectStoreError('原视频任务的提交地址与当前 API 设置不匹配，请核对服务商配置')


class VideoTaskFailed(HTTPException):
    """The provider explicitly returned a terminal task status."""

    provider_task_failed = True


class VideoPollUnknown(HTTPException):
    """Local polling stopped without confirming the accepted task's outcome."""

    submission_unknown = True

    def __init__(self, message, *, status_code=502):
        super().__init__(status_code=status_code, detail={
            'code': 'video_submission_unknown',
            'message': f'{message} 视频任务结果未知，服务商可能已扣费，未自动重新提交。',
        })


def _video_poll_secrets(provider, headers):
    yield from sensitive_provider_values(provider)
    for name, value in httpx.Headers(headers).items():
        if re.search(r'key|token|secret|auth|credential|password|cookie', name, re.I):
            yield value
            yield strip_auth_scheme(value)


def _video_poll_failure_detail(raw, task_data, status, provider, headers):
    def error_message(data):
        error = data.get('error')
        return error.get('message') if isinstance(error, dict) else error

    candidates = (task_data.get('fail_reason'), task_data.get('message'), error_message(task_data),
                  raw.get('fail_reason'), error_message(raw), raw.get('message'))
    reason = next((value for value in candidates if isinstance(value, str) and value.strip()), status)
    reason = re.sub(r'[\x00-\x1f\x7f-\x9f]+', ' ', reason)
    return redact_failure_detail(humanize_video_task_failure(reason), sensitive=_video_poll_secrets(provider, headers))


# Floor between video status rounds; IMAGE_POLL_INTERVAL can only raise it. Tests patch this attribute (#691).
VIDEO_POLL_MIN_INTERVAL = 2.0


async def wait_for_video_task(client, provider, task_id, submit_url='', *, poll_urls=None, headers=None,
                              single_round=False):
    if poll_urls is None:
        base_url = _svc.video_api_root(provider)
        if not base_url:
            raise VideoPollUnknown('服务商未配置视频查询地址。')
        try:
            poll_urls = _video_poll_urls(provider, base_url, task_id, submit_url)
        except ValueError:
            raise VideoPollUnknown('无法安全查询该服务商任务 ID。') from None
    poll_urls = tuple(poll_urls)
    if not poll_urls:
        raise VideoPollUnknown('服务商未配置视频查询地址。')

    loop = asyncio.get_running_loop()
    deadline = loop.time() + VIDEO_POLL_TIMEOUT
    budget = asyncio.timeout_at(deadline)
    backoff = max(VIDEO_POLL_MIN_INTERVAL, IMAGE_POLL_INTERVAL)
    delay = 0.0 if single_round else backoff
    unknown_streak = 0
    # #575: All candidate GETs and waits share one deadline; only GETs are retried.
    try:
        async with budget:
            while loop.time() < deadline:
                if delay:
                    await asyncio.sleep(min(delay, deadline - loop.time()))
                absent = 0
                usable = False
                rejected_status = None
                retry_after = 0.0
                for task_url in poll_urls:
                    if loop.time() >= deadline:
                        break
                    try:
                        request_headers = headers if headers is not None else _svc._main('api_headers')(provider=provider)
                    except HTTPException:
                        raise VideoPollUnknown('无法读取视频查询凭据。') from None
                    try:
                        response = await client.get(task_url, headers=request_headers, follow_redirects=False)
                    except httpx.RequestError:
                        continue
                    if loop.time() >= deadline:
                        break
                    code = response.status_code
                    if code == 404:
                        absent += 1
                        continue
                    if 500 <= code < 600 or code in (408, 425, 429):
                        try:
                            hint = _retry_after_seconds(response)
                        except OSError:
                            hint = None
                        if hint is not None:
                            retry_after = max(retry_after, min(30.0, max(1.0, hint)))
                        continue
                    if not response.is_success:
                        if rejected_status is None or code in (401, 403):
                            rejected_status = code
                        continue
                    try:
                        raw = response.json()
                    except (json.JSONDecodeError, UnicodeDecodeError):
                        continue
                    if not isinstance(raw, dict):
                        continue
                    task_data = next((raw[key] for key in ('data', 'detail') if isinstance(raw.get(key), dict)), raw)
                    status = next((value.strip().upper() for data in (task_data, raw)
                                   for key in ('status', 'task_status') if isinstance(value := data.get(key), str)
                                   and value.strip()), '')
                    if loop.time() >= deadline:
                        break
                    if status in IMAGE_TASK_UNKNOWN_STATUSES:
                        absent += 1
                        continue
                    if status in VIDEO_TASK_FAILURE_STATUSES:
                        detail = _video_poll_failure_detail(raw, task_data, status, provider, request_headers)
                        raise VideoTaskFailed(status_code=502, detail=detail)
                    if video_output_urls(raw):
                        return raw
                    if status:
                        usable = True
                        break

                if loop.time() >= deadline:
                    break
                # #235/#575: Retries with no usable observation neither clear nor add to the streak.
                if usable:
                    unknown_streak = 0
                elif rejected_status is not None:
                    raise VideoPollUnknown(f'服务商拒绝视频任务查询（HTTP {rejected_status}）。')
                elif absent == len(poll_urls):
                    unknown_streak += 1
                    if unknown_streak >= IMAGE_TASK_UNKNOWN_TERMINAL_AFTER:
                        safe_id = str(task_id)
                        if (not re.fullmatch(r'[\w.-]{1,96}', safe_id, flags=re.ASCII)
                                or redact_failure_detail(safe_id, sensitive=_video_poll_secrets(provider, request_headers)) != safe_id):
                            safe_id = ''
                        identity = f'（task_id={safe_id}）' if safe_id else ''
                        raise VideoPollUnknown(f'服务商侧视频任务不存在或状态未知{identity}。')
                if single_round:
                    raise VideoPollUnknown('本次查询未取回视频。')
                backoff = min(backoff * 1.6, 12.0)
                delay = max(backoff, retry_after)
    except TimeoutError:
        if not budget.expired():
            raise
    raise VideoPollUnknown('查询视频生成任务超时。', status_code=504)

async def wait_for_agnes_video_task(client, provider, video_id, model):
    base_url = _svc.video_api_root(provider)
    if not base_url:
        raise HTTPException(status_code=400, detail=f"{provider.get('name') or provider['id']} 未配置 Base URL")
    query_url = f"{base_url}/agnesapi?{urllib.parse.urlencode({'video_id': video_id, 'model_name': model})}"
    legacy_url = f"{base_url}/v1/videos/{urllib.parse.quote(str(video_id), safe='')}"
    deadline = time.monotonic() + VIDEO_POLL_TIMEOUT
    delay = 5.0
    last_payload = {}
    while time.monotonic() < deadline:
        await asyncio.sleep(delay)
        raw = None
        last_error = None
        for url in (query_url, legacy_url):
            try:
                response = await client.get(url, headers=_svc._main('api_headers')(provider=provider, model=model))
                response.raise_for_status()
                raw = response.json()
                break
            except Exception as exc:
                last_error = exc
        if raw is None:
            if last_error:
                raise last_error
            raise HTTPException(status_code=502, detail=f'Agnes 视频任务查询失败：{video_id}')
        last_payload = raw
        task_data = raw.get('data') if isinstance(raw.get('data'), dict) else raw
        status = str(task_data.get('status') or raw.get('status') or '').upper()
        if status in VIDEO_TASK_SUCCESS_STATUSES or video_output_urls(raw):
            return raw
        if status in VIDEO_TASK_FAILURE_STATUSES:
            error = task_data.get('error') if isinstance(task_data.get('error'), dict) else {}
            reason = task_data.get('message') or error.get('message') or raw.get('error') or raw.get('message') or str(raw)
            raise HTTPException(status_code=502, detail=humanize_video_task_failure(reason))
        delay = min(delay * 1.35, 12)
    raise HTTPException(status_code=504, detail=f'Agnes 视频生成任务超时：{last_payload or video_id}')

async def generate_agnes_video(client, payload, provider, base_url, requested_model):
    model = selected_model(requested_model, 'agnes-video-v2.0')
    width, height = agnes_video_dimensions(payload.aspect_ratio, payload.resolution, payload.width, payload.height)
    num_frames, frame_rate = agnes_video_frame_count(payload.duration, 24)
    body = {'model': model, 'prompt': str(payload.prompt or ''), 'width': width, 'height': height, 'num_frames': num_frames, 'frame_rate': frame_rate}
    image_urls = []
    image_roles = []
    for ref in (payload.images or [])[:4]:
        url = await _svc.agnes_video_image_url(ref)
        if url:
            image_urls.append(url)
            image_roles.append(str(getattr(ref, 'role', '') or '').strip().lower())
    if len(image_urls) == 1:
        body['image'] = image_urls[0]
    elif len(image_urls) > 1:
        body['extra_body'] = {'image': image_urls}
        has_frame_roles = any((role in {'first_frame', 'last_frame'} for role in image_roles))
        if payload.multimodal or has_frame_roles:
            body['extra_body']['mode'] = 'keyframes'
    if payload.seed is not None:
        body['seed'] = payload.seed
    submit_url = f'{base_url}/v1/videos'
    response = await client.post(submit_url, headers=_svc._main('api_headers')(provider=provider, model=model), json=body)
    _raise_video_submit_status(response, provider, payload.prompt)
    raw = response.json()
    video_id = str(raw.get('video_id') or '').strip()
    task_id = str(raw.get('task_id') or raw.get('id') or '').strip()
    result = raw
    if video_id and (not video_output_urls(raw)):
        result = await wait_for_agnes_video_task(client, provider, video_id, model)
    elif task_id and (not video_output_urls(raw)):
        result = await wait_for_video_task(client, provider, task_id, submit_url)
    urls = video_output_urls(result)
    if not urls:
        raise HTTPException(status_code=502, detail=f'Agnes 视频生成成功但没有返回视频：{result}')
    local_urls = [await _svc._main('save_remote_video_to_output')(url) for url in urls]
    return {'videos': local_urls, 'task_id': task_id or video_id, 'video_id': video_id or None, 'raw': result}

async def generate_lingjing_openai_video(client, payload, provider, base_url, requested_model):
    """灵境 API OpenAI 视频格式：POST /v1/videos，参考图走 multipart input_reference。"""
    submit_url = f'{base_url}/v1/videos'
    data = {'model': lingjing_openai_video_model(selected_model(requested_model, 'veo_3_1-fast')), 'prompt': str(payload.prompt or ''), 'seconds': yuli_video_seconds(payload.duration), 'size': yuli_openai_size(payload.aspect_ratio or payload.size), 'watermark': 'true' if payload.watermark else 'false'}
    files = []
    for ref in (payload.images or [])[:3]:
        ref_file = await _svc.yuli_fetch_reference_bytes(client, getattr(ref, 'url', ''))
        if ref_file:
            files.append(('input_reference', ref_file))
    headers = _svc._main('api_headers')(json_body=False, provider=provider)
    if files:
        response = await client.post(submit_url, headers=headers, data=data, files=files)
    else:
        multipart_fields = [(key, (None, value)) for key, value in data.items()]
        response = await client.post(submit_url, headers=headers, files=multipart_fields)
    _raise_video_submit_status(response, provider, payload.prompt)
    try:
        raw = response.json()
    except Exception as exc:
        resp_text = (response.text or '')[:500]
        raise HTTPException(status_code=502, detail=f'灵境 API 视频接口返回非 JSON 响应（状态 {response.status_code}）：{resp_text}') from exc
    task_id = str(raw.get('id') or extract_task_id(raw) or raw.get('task_id') or '').strip()
    result = raw
    if task_id and (not video_output_urls(raw)):
        result = await wait_for_video_task(client, provider, task_id, submit_url)
    urls = video_output_urls(result)
    if not urls:
        raise HTTPException(status_code=502, detail=f'灵境 API 视频生成成功但没有返回视频：{result}')
    local_urls = [await _svc._main('save_remote_video_to_output')(url) for url in urls]
    return {'videos': local_urls, 'task_id': task_id, 'raw': result}

_SOON_PENDING = {'pending', 'in_progress', ''}


def _soon_video_body(payload, request_model, references):
    # 请求体用 OpenRouter 自己的模型名（实测带 openrouter/ 前缀回 400 "does not exist"）。
    body = {'model': request_model, 'prompt': str(payload.prompt or ''), 'duration': int(payload.duration), 'generate_audio': bool(payload.generate_audio)}
    if payload.aspect_ratio:
        body['aspect_ratio'] = payload.aspect_ratio
    if payload.resolution:
        body['resolution'] = payload.resolution
    if payload.seed is not None:
        body['seed'] = payload.seed
    frame_images, input_references = [], []
    for url, role in references:
        if not url:
            continue
        item = {'type': 'image_url', 'image_url': {'url': url}}
        if role in {'first_frame', 'last_frame'}:
            frame_images.append({**item, 'frame_type': role})
        else:
            input_references.append(item)
    if frame_images:
        body['frame_images'] = frame_images
    if input_references:
        body['input_references'] = input_references
    return body


async def _soon_video_submit(client, root, headers, body, *, strict=False):
    options = {'follow_redirects': False} if strict else {}
    return await client.post(root, headers=headers, json=body, **options)


async def _soon_video_get_status(client, job_url, headers, *, strict=False):
    options = {'follow_redirects': False} if strict else {}
    response = await client.get(job_url, headers=headers, **options)
    response.raise_for_status()
    return response.json()


async def generate_soon_openrouter_video(client, payload, provider, base_url, requested_model):
    # 格式来自 soon 模型页 bundle（ModelDetailPage）与 OpenRouter 视频 API 文档；提交、查询、下载都要带同一渠道分组头。
    root = soon_video_submit_url(base_url)
    headers = {**_svc._main('api_headers')(provider=provider), SOON_VIDEO_CHANNEL_HEADER: SOON_VIDEO_CHANNEL}
    references = ((
        _svc.reference_to_data_url({'url': getattr(ref, 'url', '')}, max_size=2048),
        str(getattr(ref, 'role', '') or '').strip(),
    ) for ref in payload.images or [])
    body = _soon_video_body(payload, requested_model.split('/', 1)[1], references)
    response = await _soon_video_submit(client, root, headers, body)
    _raise_video_submit_status(response, provider, payload.prompt)
    raw = response.json()
    job_id = str(raw.get('id') or '').strip()
    if not job_id:
        raise HTTPException(status_code=502, detail=f'soon 视频接口没有返回任务 ID：{raw}')
    job_url = soon_video_status_url(root, job_id)
    deadline = time.monotonic() + VIDEO_POLL_TIMEOUT
    delay = 5.0
    while str(raw.get('status') or '').lower() in _SOON_PENDING:
        if time.monotonic() >= deadline:
            raise HTTPException(status_code=504, detail=f'soon 视频生成任务超时：{job_id}')
        await asyncio.sleep(delay)
        delay = min(delay * 1.35, 12)
        raw = await _soon_video_get_status(client, job_url, headers)
    if str(raw.get('status')).lower() != 'completed':
        raise HTTPException(status_code=502, detail=humanize_video_task_failure(raw.get('error') or f"任务状态 {raw.get('status')}"))
    # urls 是免 Key 的签名地址，可直接走通用下载；只有 unsigned_urls 时必须带 Key 和分组头从 /content 取。
    signed = [str(url) for url in raw.get('urls') or [] if url]
    if signed:
        local_urls = [await _svc._main('save_remote_video_to_output')(url) for url in signed]
    else:
        content = await client.get(f'{job_url}/content', params={'index': 0}, headers=headers, follow_redirects=True)
        content.raise_for_status()
        if 'json' in (content.headers.get('Content-Type') or '').lower() or not content.content:
            raise HTTPException(status_code=502, detail=f'soon 视频生成完成但没有返回视频：{raw}')
        filename = f'video_{uuid.uuid4().hex[:10]}.mp4'
        with open(_svc.output_path_for(filename, 'output'), 'wb') as handle:
            handle.write(content.content)
        local_urls = [_svc.output_url_for(filename, 'output')]
    return {'videos': local_urls, 'task_id': job_id, 'raw': raw}


_AGENT_SOON_PENDING = _SOON_PENDING | {'queued', 'submitted', 'accepted', 'processing', 'running'}
_AGENT_SOON_REPORTED_ACCEPTANCE = (_AGENT_SOON_PENDING - {''}) | {'completed'}
_AGENT_SOON_REJECTED_HTTP = {400, 401, 403, 404, 405, 413, 415, 422, 429}
_AGENT_SOON_TRANSIENT_HTTP = {408, 425, 429, 500, 502, 503, 504}


def _agent_soon_status(raw):
    status = raw.get('status')
    return status.strip().lower() if isinstance(status, str) else ''


def _agent_soon_failure(status):
    return status.upper() in VIDEO_TASK_FAILURE_STATUSES


def _agent_soon_acceptance_evidence(raw):
    return any((
        item.get('urls') or item.get('unsigned_urls') or item.get('polling_url')
        or any(item.get(key) for key in ('id', 'task_id', 'taskId', 'submit_id', 'video_id', 'videoId'))
        or _agent_soon_status(item) in _AGENT_SOON_REPORTED_ACCEPTANCE
        or str(item.get('task_status') or '').strip().lower() in _AGENT_SOON_REPORTED_ACCEPTANCE
    ) for item in _video_reply_envelopes(raw)) or bool(video_output_urls(raw))


async def _poll_agent_soon_video(client, route, task_id, raw=None, *, single_round=False):
    job_url = route.task_url(task_id)
    headers = route.headers
    delay = 5.0 if raw is not None else 0.0
    budget = asyncio.timeout(VIDEO_POLL_TIMEOUT)
    try:
        async with budget:
            while True:
                if isinstance(raw, dict):
                    status = _agent_soon_status(raw)
                    observed_id = raw.get('id', task_id)
                    if observed_id != task_id:
                        raise VideoPollUnknown('视频查询回执与原任务不匹配。')
                    if status == 'completed':
                        return raw
                    if _agent_soon_failure(status):
                        raise VideoTaskFailed(status_code=502, detail='Soon 明确报告视频任务失败。')
                    if status not in _AGENT_SOON_PENDING:
                        raise VideoPollUnknown('Soon 视频任务状态无法核验。')
                if delay:
                    await asyncio.sleep(delay)
                try:
                    raw = await _soon_video_get_status(client, job_url, headers, strict=True)
                except httpx.HTTPStatusError as exc:
                    if exc.response.status_code not in _AGENT_SOON_TRANSIENT_HTTP:
                        raise VideoPollUnknown('Soon 拒绝了原视频任务查询。') from None
                    raw = None
                except (httpx.RequestError, ValueError):
                    raw = None
                except Exception:
                    raise VideoPollUnknown('无法安全查询原 Soon 视频任务。') from None
                if single_round and (not isinstance(raw, dict) or _agent_soon_status(raw) in _AGENT_SOON_PENDING):
                    raise VideoPollUnknown('本次查询未取回视频。')
                delay = min(max(delay * 1.35, 5.0), 12.0)
    except TimeoutError:
        if not budget.expired():
            raise
    raise VideoPollUnknown('查询 Soon 视频任务超时。', status_code=504)


async def _save_agent_soon_video(client, url, *, headers, params=None):
    # Only verified video bytes become a local result; never return a signed/provider URL.
    output_dir = Path(_svc.output_path_for('', 'output'))
    fd, name = tempfile.mkstemp(prefix='.agent-video-', suffix='.tmp', dir=output_dir)
    path = Path(name)
    try:
        with os.fdopen(fd, 'wb') as handle:
            total = 0
            limit = _svc._main('PROJECT_GENERATED_VIDEO_MAX_BYTES')
            async with asyncio.timeout(VIDEO_POLL_TIMEOUT):
                async with client.stream('GET', url, params=params,
                                         headers={**headers, 'Accept-Encoding': 'identity'}, follow_redirects=False) as response:
                    response.raise_for_status()
                    if (response.status_code != 200 or response.headers.get('content-encoding', 'identity').lower() != 'identity'):
                        raise ValueError
                    async for chunk in response.aiter_bytes(1024 * 1024):
                        total += len(chunk)
                        if total > limit:
                            raise ValueError
                        handle.write(chunk)
        _width, _height, mime_type = validate_generated_video(path)
        suffix = {'video/mp4': '.mp4', 'video/webm': '.webm', 'video/x-msvideo': '.avi'}[mime_type]
        filename = f'video_{uuid.uuid4().hex}{suffix}'
        local_url = _svc.output_url_for(filename, 'output')
        path.replace(output_dir / filename)
        return local_url
    finally:
        path.unlink(missing_ok=True)


async def _agent_soon_result(client, route, task_id, raw=None, *, single_round=False):
    raw = await _poll_agent_soon_video(client, route, task_id, raw, single_round=single_round)
    try:
        signed = [] if raw.get('urls') is None else raw['urls']
        unsigned = [] if raw.get('unsigned_urls') is None else raw['unsigned_urls']
        if not isinstance(signed, list) or not isinstance(unsigned, list) or len(signed) > 1 or len(unsigned) > 1:
            raise ValueError
        # Ignore all response URLs. Only this account-, channel-, and receipt-bound content path can deliver bytes.
        local_url = await _save_agent_soon_video(client, f'{route.task_url(task_id)}/content',
                                                 headers=route.headers, params={'index': 0})
    except Exception:
        raise VideoPollUnknown('无法安全下载原 Soon 视频任务的唯一结果。') from None
    return {'videos': [local_url], 'task_id': task_id}


def _agent_video_not_sent(status_code, code, message):
    error = HTTPException(status_code=status_code, detail={'code': code, 'message': message})
    error.definitely_not_sent = True
    return error


async def _execute_agent_soon_video(payload, provider, plan: AgentVideoPlan, on_provider_task, before_submit):
    if not callable(before_submit):
        raise _agent_video_not_sent(400, 'agent_video_dispatch_required', 'Agent 视频必须先取得持久提交许可。')
    if not callable(on_provider_task):
        raise _agent_video_not_sent(400, 'agent_video_receipt_required', 'Agent 视频必须能持久化原任务回执。')
    try:
        current, route, frame_url = await asyncio.to_thread(_prepare_agent_video_execution, payload, provider, plan)
    except HTTPException as exc:
        exc.definitely_not_sent = True
        raise
    references = ((frame_url, 'first_frame'),) if frame_url else ()
    body = _soon_video_body(current, route.request_model, references)
    from app.services.image_transport import shared_tls_context
    async with _create_upstream_async_client(AGENT_VIDEO_SUBMIT_URL, direct=load_upstream_direct(),
                                            timeout=VIDEO_POLL_TIMEOUT, follow_redirects=False,
                                            verify=await shared_tls_context()) as client:
        try:
            permitted = await before_submit()
        except HTTPException as exc:
            exc.definitely_not_sent = True
            raise
        except Exception:
            permitted = False
        if permitted is not True:
            raise _agent_video_not_sent(409, 'agent_video_dispatch_refused', '未取得 Agent 视频持久提交许可。')
        # This is the only Agent submit call; no redirect, transport retry or alternate route.
        try:
            response = await _soon_video_submit(client, AGENT_VIDEO_SUBMIT_URL, route.headers, body, strict=True)
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
            raise _agent_video_not_sent(502, 'agent_video_not_sent', '未建立到 Soon 的提交连接；没有自动重新提交。') from None
        except Exception:
            raise VideoPollUnknown('Soon 视频提交连接异常。') from None
        malformed = False
        try:
            raw = response.json()
        except ValueError:
            raw = None
            malformed = response.content.lstrip().startswith((b'{', b'['))
        except Exception:
            raise VideoPollUnknown('Soon 的视频提交回应无法安全解析。') from None
        task_id = raw.get('id') if isinstance(raw, dict) else None
        status = _agent_soon_status(raw) if isinstance(raw, dict) else ''
        try:
            accepted = _agent_soon_acceptance_evidence(raw)
        except Exception:
            raise VideoPollUnknown('Soon 的视频提交回应无法安全核验。') from None
        if not route.valid_task_id(task_id) or (not response.is_success and status not in _AGENT_SOON_REPORTED_ACCEPTANCE):
            failure = None
            if not accepted and not malformed:
                failure = _video_submit_response_failure(response, raw, (payload.prompt, *_video_poll_secrets(provider, route.headers)))
            if not accepted and not malformed and (
                    response.status_code in _AGENT_SOON_REJECTED_HTTP or (response.is_success and _agent_soon_failure(status))):
                error = HTTPException(status_code=response.status_code if not response.is_success else 502, detail={
                    'code': 'agent_video_submit_rejected', 'message': 'Soon 明确拒绝了视频提交；没有自动重新提交。',
                })
                raise _with_video_submit_failure(error, failure)
            # A readable 402 explains the problem without changing the legacy unknown result.
            raise _with_video_submit_failure(VideoPollUnknown('Soon 未返回可核验的原视频任务回执。'), failure)
        try:
            persisted = await on_provider_task(route.receipt(task_id))
        except Exception:
            persisted = False
        if persisted is not True:
            raise VideoPollUnknown('原 Soon 视频回执未能持久化，未开始查询或下载。')
        if not response.is_success:
            raise VideoPollUnknown('Soon 返回了相互矛盾的提交状态，未开始查询。')
        return await _agent_soon_result(client, route, task_id, raw)


async def recover_agent_video(provider: Mapping[str, Any], receipt: Mapping[str, Any], model: str, *, single_round=False):
    """Read the original Agent video via exact GETs, never a new generation request."""
    route, task_id = await asyncio.to_thread(_open_agent_video_receipt, provider, receipt, model)
    from app.services.image_transport import shared_tls_context
    async with _create_upstream_async_client(route.task_url(task_id), direct=load_upstream_direct(),
                                            timeout=VIDEO_POLL_TIMEOUT, follow_redirects=False,
                                            verify=await shared_tls_context()) as client:
        return await _agent_soon_result(client, route, task_id, single_round=single_round)


async def generate_yuli_openai_video(client, payload, provider, base_url, requested_model):
    """玉玉API veo3.1 走 OpenAI multipart 格式 /v1/videos，支持 seconds 时长控制。"""
    submit_url = f'{base_url}/v1/videos'
    data = {'model': yuli_openai_model_name(requested_model), 'prompt': str(payload.prompt or ''), 'seconds': yuli_video_seconds(payload.duration), 'size': yuli_openai_size(payload.aspect_ratio), 'watermark': 'true' if payload.watermark else 'false'}
    files = {}
    for ref in (payload.images or [])[:1]:
        ref_file = await _svc.yuli_fetch_reference_bytes(client, getattr(ref, 'url', ''))
        if ref_file:
            files['input_reference'] = ref_file
            break
    headers = _svc._main('api_headers')(json_body=False, provider=provider)
    if files:
        response = await client.post(submit_url, headers=headers, data=data, files=files)
    else:
        multipart_fields = {key: (None, value) for key, value in data.items()}
        response = await client.post(submit_url, headers=headers, files=multipart_fields)
    _raise_video_submit_status(response, provider, payload.prompt)
    try:
        raw = response.json()
    except Exception as exc:
        resp_text = (response.text or '')[:500]
        raise HTTPException(status_code=502, detail=f'玉玉API 视频接口返回非 JSON 响应（状态 {response.status_code}）：{resp_text}') from exc
    task_id = raw.get('id') or extract_task_id(raw) or raw.get('task_id')
    result = raw
    if task_id and (not video_output_urls(raw)):
        result = await wait_for_video_task(client, provider, task_id, submit_url)
    urls = video_output_urls(result)
    if not urls:
        raise HTTPException(status_code=502, detail=f'视频生成成功但没有返回视频：{result}')
    local_urls = [await _svc._main('save_remote_video_to_output')(url) for url in urls]
    return {'videos': local_urls, 'task_id': task_id, 'raw': result}

async def generate_kling_video(client, payload, provider, base_url, requested_model):
    """快手可灵官方格式：POST /kling/v1/videos/text2video，查询 GET /kling/v1/images/text2video/{task_id}。"""
    submit_url = f'{base_url}/kling/v1/videos/text2video'
    data = {
        'model_name': kling_model_name(requested_model),
        'prompt': str(payload.prompt or ''),
        'aspect_ratio': kling_aspect_ratio(payload.aspect_ratio or payload.size),
        'duration': kling_duration(payload.duration),
        'mode': 'pro' if getattr(payload, 'quality', '') == 'pro' else 'std',
    }
    if payload.negative_prompt:
        data['negative_prompt'] = str(payload.negative_prompt or '')[:200]
    headers = _svc._main('api_headers')(json_body=False, provider=provider)
    response = await client.post(submit_url, headers=headers, json=data)
    _raise_video_submit_status(response, provider, payload.prompt)
    try:
        raw = response.json()
    except Exception as exc:
        resp_text = (response.text or '')[:500]
        raise HTTPException(status_code=502, detail=f'可灵视频接口返回非 JSON 响应（状态 {response.status_code}）：{resp_text}') from exc
    task_id = str(raw.get('data') or {}).get('task_id') if isinstance(raw.get('data'), dict) else None
    if not task_id:
        task_id = str(raw.get('task_id') or extract_task_id(raw) or '').strip()
    if not task_id:
        raise HTTPException(status_code=502, detail=f'可灵视频接口未返回任务 ID：{raw}')
    task_status = (raw.get('data') or {}).get('task_status') if isinstance(raw.get('data'), dict) else None
    result = raw
    if task_status != 'succeed':
        result = await wait_for_kling_video_task(client, provider, task_id)
    urls = kling_video_output_urls(result)
    if not urls:
        raise HTTPException(status_code=502, detail=f'可灵视频生成成功但没有返回视频：{result}')
    local_urls = [await _svc._main('save_remote_video_to_output')(url) for url in urls]
    return {'videos': local_urls, 'task_id': task_id, 'raw': result}

async def wait_for_kling_video_task(client, provider, task_id):
    query_url = f'{_svc.video_api_root(provider)}/kling/v1/videos/text2video/{task_id}'
    headers = _svc._main('api_headers')(json_body=False, provider=provider)
    deadline = time.monotonic() + VIDEO_POLL_TIMEOUT
    last_detail = ''
    while time.monotonic() < deadline:
        try:
            response = await client.get(query_url, headers=headers)
            response.raise_for_status()
            body = response.json()
        except Exception as exc:
            await asyncio.sleep(2.0)
            last_detail = f'查询失败：{exc}'
            continue
        data = body.get('data') if isinstance(body.get('data'), dict) else {}
        task_status = str(data.get('task_status') or body.get('task_status') or '').strip()
        if task_status == 'succeed':
            return body
        if task_status == 'failed':
            detail = str(data.get('task_status_msg') or body.get('task_status_msg') or last_detail or '任务失败')
            raise HTTPException(status_code=502, detail=f'可灵视频任务失败：{detail}')
        last_detail = str(data.get('task_status_msg') or '') or last_detail
        await asyncio.sleep(3.0)
    raise HTTPException(status_code=502, detail=f'可灵视频任务超时：{last_detail or "任务未在限定时间内完成"}')

def kling_model_name(requested_model):
    model_id = str(requested_model or '').strip().lower()
    if model_id == 'kling-video-v3' or model_id.startswith('kling-video-v1'):
        return 'kling-v1-6'
    if model_id.startswith('kling-v1'):
        return 'kling-v1-6'
    return str(requested_model or 'kling-v1-6')

def kling_aspect_ratio(size):
    ratio = _svc._main('gemini_supported_aspect_ratio')(size)
    if ratio in ('16:9', '9:16', '1:1'):
        return ratio
    return '16:9'

def kling_duration(duration):
    try:
        seconds = int(float(duration or 0))
    except (TypeError, ValueError):
        seconds = 0
    return '10' if seconds >= 10 else '5'

def kling_video_output_urls(raw):
    urls = []
    data = raw.get('data') if isinstance(raw.get('data'), dict) else {}
    result = data.get('task_result') if isinstance(data.get('task_result'), dict) else {}
    videos = result.get('videos') if isinstance(result.get('videos'), list) else []
    for item in videos:
        if isinstance(item, dict):
            url = str(item.get('url') or '').strip()
            if url:
                urls.append(url)
    return urls or video_output_urls(raw)

def project_video_candidate_inline_reference_kinds(provider: Mapping[str, Any], model: str) -> set[str]:
    if is_runninghub_provider(provider) or is_apimart_provider(provider) or is_yuli_provider(provider) or is_agnes_provider(provider, model):
        return set()
    if is_volcengine_provider(provider):
        base_url = _svc.video_api_root(provider)
        is_proxy = bool(urllib.parse.urlparse(base_url).path.rstrip('/'))
        return {'video', 'audio'} if is_proxy else {'audio'}
    return {'video', 'audio'}

def project_video_candidate_execution_incompatible_parameters(provider: Mapping[str, Any], model: str, references: List[Dict[str, Any]]) -> List[str]:
    """Return synchronous execution blockers for one concrete route candidate."""
    incompatible: List[str] = []

    def add(name: str) -> None:
        if name not in incompatible:
            incompatible.append(name)
    if is_runninghub_provider(provider):
        wallet_key = str(provider.get('wallet_api_key') or '').strip() or _svc._main('runninghub_wallet_key_value')()
        if not wallet_key:
            add('api_key')
    else:
        if not _svc.video_api_root(provider):
            add('base_url')
        if not _svc._main('provider_env_key_value')(str(provider.get('id') or '')):
            add('api_key')
    inline_kinds = project_video_candidate_inline_reference_kinds(provider, model)
    if inline_kinds:
        for reference in references:
            if str(reference.get('kind') or '').strip().lower() not in inline_kinds:
                continue
            path = Path(str(reference.get('path') or ''))
            try:
                if path.stat().st_size > _svc._main('PROJECT_VIDEO_REFERENCE_INLINE_MAX_BYTES'):
                    add('reference_size')
                    break
            except OSError:
                add('reference_size')
                break
    return incompatible

def video_adapter_incompatible_parameters(payload: CanvasVideoRequest, provider: Mapping[str, Any]) -> List[str]:
    """Return parameters the selected video adapter cannot preserve."""
    incompatible: List[str] = []

    def add(name: str) -> None:
        if name not in incompatible:
            incompatible.append(name)
    if str(payload.media_type or 'video').strip().lower() != 'video':
        add('media_type')
    parsed_width, parsed_height = parse_size_pair(payload.size)
    if parsed_width and parsed_height:
        if payload.width is not None and payload.width != parsed_width:
            add('width')
        if payload.height is not None and payload.height != parsed_height:
            add('height')
    elif payload.width is not None or payload.height is not None:
        add('size')
    quality = str(payload.quality or 'auto').strip().lower() or 'auto'
    size = str(payload.size or '').strip()
    aspect_ratio = str(payload.aspect_ratio or '').strip()
    resolution = str(payload.resolution or '').strip().lower()
    image_count = len(payload.images or [])
    video_count = len(payload.videos or [])
    audio_count = len(payload.audios or [])
    if effective_protocol(provider, payload.model) not in VIDEO_EXECUTION_PROTOCOLS:
        add('protocol')
    is_runninghub = is_runninghub_provider(provider)
    is_apimart = is_apimart_provider(provider)
    is_volcengine = is_volcengine_provider(provider)
    volc_is_proxy = bool(is_volcengine and urllib.parse.urlparse(_svc.video_api_root(provider)).path.rstrip('/'))
    is_volcengine_direct = is_volcengine and (not volc_is_proxy)
    is_yuli = is_yuli_provider(provider)
    is_lingjing = is_lingjing_provider(provider)
    is_agnes = is_agnes_provider(provider, payload.model)
    specialized = is_runninghub or is_apimart or is_volcengine_direct or is_yuli or is_lingjing or is_agnes
    if not specialized:
        if audio_count and 'protocol' not in incompatible:
            requested_model = (payload.model or 'veo3-fast').strip()
            # The unified wire format has no verified audio-reference field (#525).
            if (_svc._main('is_unified_format_video_model')(requested_model)
                    and not _svc._main('is_kling_model')(requested_model)
                    and not is_soon_openrouter_video_model(provider, requested_model)):
                add('audio_reference')
        return incompatible
    if quality != 'auto':
        add('quality')
    if is_runninghub:
        if payload.width is not None:
            add('width')
        if payload.height is not None:
            add('height')
        if size:
            add('size')
        if image_count > 10:
            add('image_reference_count')
        if video_count:
            add('video_reference_count')
        if audio_count:
            add('audio_reference_count')
        if payload.seed is not None:
            add('seed')
        if payload.enhance_prompt:
            add('enhance_prompt')
        if payload.enable_upsample:
            add('enable_upsample')
        if canvas_video_camera_fixed(payload):
            add('camera_fixed')
        if payload.return_last_frame:
            add('return_last_frame')
        return incompatible
    if is_apimart:
        if payload.width is not None:
            add('width')
        if payload.height is not None:
            add('height')
        if size:
            add('size')
        is_veo31 = is_apimart_veo31_model(payload.model)
        if is_veo31:
            if payload.duration < 4 or payload.duration > 8:
                add('duration')
            if aspect_ratio not in {'16:9', '9:16'}:
                add('aspect_ratio')
            if resolution and resolution not in {'720p', '1080p', '4k'}:
                add('resolution')
            veo_model = apimart_veo31_model(payload.model)
            image_limit = 0 if veo_model == 'veo3.1-lite' else 2 if veo_model == 'veo3.1-quality' else 3
            if video_count:
                add('video_reference_count')
            if audio_count:
                add('audio_reference_count')
            if payload.seed is not None:
                add('seed')
            if payload.return_last_frame:
                add('return_last_frame')
            if payload.generate_audio:
                add('generate_audio')
        else:
            if payload.duration < 4 or payload.duration > 15:
                add('duration')
            if aspect_ratio and apimart_video_size(aspect_ratio) != aspect_ratio and (aspect_ratio != 'keep_ratio'):
                add('aspect_ratio')
            image_limit = 9
            role_count = sum((1 for ref in payload.images or [] if str(getattr(ref, 'role', '') or '').strip() in {'first_frame', 'last_frame', 'reference_image'}))
            if role_count and role_count != image_count:
                add('image_reference_count')
            if role_count and video_count:
                add('video_reference_count')
        if image_count > image_limit:
            add('image_reference_count')
        if not is_veo31 and video_count > 3:
            add('video_reference_count')
        if not is_veo31 and audio_count > 3:
            add('audio_reference_count')
        if payload.enhance_prompt:
            add('enhance_prompt')
        if payload.enable_upsample:
            add('enable_upsample')
        if payload.watermark:
            add('watermark')
        if canvas_video_camera_fixed(payload):
            add('camera_fixed')
        return incompatible
    if is_volcengine_direct:
        if payload.width is not None:
            add('width')
        if payload.height is not None:
            add('height')
        if size:
            add('size')
        if payload.duration < 1 or payload.duration > 60:
            add('duration')
        if image_count > 9:
            add('image_reference_count')
        accepted_image_count = 0
        frame_roles_used = set()
        for ref in (payload.images or [])[:9]:
            role = volcengine_content_role(getattr(ref, 'role', ''), 'image')
            if role in {'first_frame', 'last_frame'}:
                if role in frame_roles_used:
                    continue
                frame_roles_used.add(role)
                accepted_image_count += 1
            elif payload.multimodal:
                accepted_image_count += 1
            elif 'first_frame' not in frame_roles_used:
                frame_roles_used.add('first_frame')
                accepted_image_count += 1
        if accepted_image_count != image_count:
            add('image_reference_count')
        if video_count > 3 or any((not is_private_asset_url(str(value or '').strip()) for value in payload.videos or [])):
            add('video_reference_count')
        if audio_count > 3:
            add('audio_reference_count')
        if image_count > 1 and (not payload.multimodal) and (not any((str(getattr(ref, 'role', '') or '').strip().lower() in {'first_frame', 'last_frame'} for ref in payload.images or []))):
            add('image_reference_count')
        if resolution and (not volcengine_video_resolution(resolution)):
            add('resolution')
        if payload.enhance_prompt:
            add('enhance_prompt')
        if payload.enable_upsample:
            add('enable_upsample')
        if payload.return_last_frame:
            add('return_last_frame')
        return incompatible
    if is_agnes:
        if size:
            add('size')
        if payload.duration != 5:
            add('duration')
        if image_count > 4:
            add('image_reference_count')
        if video_count:
            add('video_reference_count')
        if audio_count:
            add('audio_reference_count')
        has_width = payload.width is not None
        has_height = payload.height is not None
        if has_width != has_height:
            add('width' if has_width else 'height')
        if has_width and has_height:
            if aspect_ratio not in {'', '16:9'}:
                add('aspect_ratio')
            if resolution:
                add('resolution')
        else:
            if aspect_ratio and aspect_ratio not in {'16:9', '9:16', '4:3', '3:4', '1:1', '21:9', '9:21'}:
                add('aspect_ratio')
            if resolution and resolution not in {'480p', '720p', '780p', '1080p'}:
                add('resolution')
        if payload.enhance_prompt:
            add('enhance_prompt')
        if payload.enable_upsample:
            add('enable_upsample')
        if payload.watermark:
            add('watermark')
        if canvas_video_camera_fixed(payload):
            add('camera_fixed')
        if payload.return_last_frame:
            add('return_last_frame')
        if payload.generate_audio:
            add('generate_audio')
        return incompatible
    if is_yuli or is_lingjing:
        if payload.width is not None:
            add('width')
        if payload.height is not None:
            add('height')
        if size:
            add('size')
        if resolution:
            add('resolution')
        yuli_openai = bool(is_yuli and yuli_is_veo_openai_model(payload.model))
        image_limit = 1 if yuli_openai else 3
        if image_count > image_limit:
            add('image_reference_count')
        if video_count:
            add('video_reference_count')
        if audio_count:
            add('audio_reference_count')
        if aspect_ratio and aspect_ratio not in {'16:9', '9:16'}:
            add('aspect_ratio')
        if is_yuli and (not yuli_openai) and (payload.duration != 5):
            add('duration')
        if payload.seed is not None:
            add('seed')
        if (not is_yuli or yuli_openai) and payload.enhance_prompt:
            add('enhance_prompt')
        if (not is_yuli or yuli_openai) and payload.enable_upsample:
            add('enable_upsample')
        if is_yuli and (not yuli_openai) and payload.watermark:
            add('watermark')
        if canvas_video_camera_fixed(payload):
            add('camera_fixed')
        if payload.return_last_frame:
            add('return_last_frame')
        if payload.generate_audio:
            add('generate_audio')
    return incompatible

def _video_reply_envelopes(raw):
    records = [raw]
    while records:
        item = records.pop()
        if isinstance(item, list):
            records.extend(reversed(item))
        elif isinstance(item, dict):
            yield item
            records.extend(item.get(key) for key in ('content', 'results', 'result', 'detail', 'data'))


def _video_submit_reason(response, raw, envelopes, sensitive):
    text = response.text
    if raw is None and (looks_like_html_response(text) or 'text/html' in response.headers.get('content-type', '').lower()):
        return ('上游视频接口返回了网页 HTML，而不是 JSON。API 设置里的 Base URL 指到了第三方聚合平台的管理后台/网页入口，'
                '或该平台不支持当前视频接口路径，请核对实际 API 地址及视频端点。')
    reason = (raw if isinstance(raw, str) else text if raw is None else '')
    for item in envelopes:
        error = item.get('error')
        values = [item.get('fail_reason'), error.get('message') if isinstance(error, dict) else error,
                  item.get('message'), item.get('detail')]
        value = next((value for value in values if isinstance(value, str) and value.strip()), '')
        if value:
            reason = value
            break
    if looks_like_html_response(reason):
        return '上游视频接口返回了 HTML 诊断，请核对 API 设置里的 Base URL 和视频端点。'
    reason = re.sub(r'[\x00-\x1f\x7f-\x9f\ud800-\udfff]', ' ', reason).strip()
    return redact_failure_detail(reason, sensitive=sensitive)


def _video_submit_status_has_display(status):
    return 400 <= status < 500 and status not in (408, 425, 429)


def _video_submit_response_failure(response, raw, sensitive):
    if not _video_submit_status_has_display(response.status_code):
        return None

    def video_error_reason(item):
        error = item.get('error')
        return error.get('message') if isinstance(error, dict) else None

    envelopes = list(_video_reply_envelopes(raw))
    candidates = (
        [video_error_reason(item) for item in envelopes]
        + [value for item in envelopes for value in (item.get('message'), item.get('detail'))]
        + [value for item in envelopes for value in (item.get('error'), item.get('fail_reason'), item.get('msg'))]
        + [raw if isinstance(raw, str) else response.text if raw is None else None]
    )
    reason = next((v for v in candidates if isinstance(v, str) and v.strip()), '')
    if looks_like_html_response(reason) or (raw is None and 'text/html' in response.headers.get('content-type', '').lower()):
        reason = ''
    reason = re.sub(r'[\x00-\x1f\x7f-\x9f\ud800-\udfff]', ' ', reason).strip()
    return video_submit_failure(response.status_code, reason, sensitive=sensitive)


def _with_video_submit_failure(error, failure):
    if failure:
        error.video_submit_failure = failure
        reason = f"上游视频接口错误：{failure['message']}"
        if failure['code'] == 'CONTENT_REJECTED':
            reason = f"{reason} {failure['hint']}"
        if isinstance(error.detail, dict):
            error.detail = {**error.detail, 'message': f"{error.detail['message']} {reason}"}
        else:
            error.detail = reason
    return error


def _raise_video_submit_status(response, provider, prompt):
    # Only the actual POST rejection gets this display; upload and poll errors have other owners.
    if _video_submit_status_has_display(response.status_code):
        try:
            raw = response.json()
        except ValueError:
            raw = None
        if not _agent_soon_acceptance_evidence(raw):
            failure = _video_submit_response_failure(
                response, raw, (prompt, *_video_poll_secrets(provider, response.request.headers)),
            )
            raise _with_video_submit_failure(HTTPException(status_code=response.status_code), failure)
    response.raise_for_status()


_BROWSER_VIDEO = object()


async def execute_canvas_video(payload: CanvasVideoRequest, provider: Mapping[str, Any], on_provider_task=None,
                               *, agent_video_plan=_BROWSER_VIDEO, before_submit=None):
    if agent_video_plan is not _BROWSER_VIDEO:
        return await _execute_agent_soon_video(payload, provider, agent_video_plan, on_provider_task, before_submit)
    if before_submit is not None:
        raise _agent_video_not_sent(400, 'agent_video_dispatch_without_plan', 'Agent 视频提交许可不能用于浏览器分支。')
    incompatible = video_adapter_incompatible_parameters(payload, provider)
    if incompatible:
        message = str(provider.get('name') or provider['id']) + ' 不支持请求的参数'
        if 'audio_reference' in incompatible:
            message = '该模型或接口不支持音频参考，请移除音频后重试。'
        raise HTTPException(status_code=400, detail={'code': 'unsupported_video_adapter_parameters', 'message': message})
    adapter_label, adapter_ready = _svc._main('video_adapter_label')(payload.model, provider)
    if not adapter_ready:
        raise HTTPException(status_code=400, detail=f"模型 {payload.model} 未适配（{adapter_label}）。可用适配器：官方-可灵/火山/RunningHub、中转站统一格式(veo3.1/wan 等)、OpenAI 兼容。请先在 API 设置中更换为已适配模型。")
    if is_runninghub_provider(provider):
        try:
            return await generate_runninghub_video(payload, provider)
        except HTTPException as exc:
            logger.error(f'RunningHub 视频生成失败 model={payload.model}: {exc.detail}')
            raise
        except httpx.HTTPStatusError as exc:
            text = exc.response.text
            raise HTTPException(status_code=exc.response.status_code, detail=f'RunningHub 视频接口错误：{text}') from exc
        except httpx.HTTPError as exc:
            log_net_error(f'视频(RunningHub) 网络/TLS错误 model={payload.model}', exc)
            raise HTTPException(status_code=502, detail=f'请求 RunningHub 视频接口失败：{exc}') from exc
    base_url = _svc.video_api_root(provider)
    if not base_url:
        raise HTTPException(status_code=400, detail=f"{provider.get('name') or provider['id']} 未配置 Base URL")
    api_key = _svc._main('provider_env_key_value')(provider['id'])
    if not api_key:
        raise HTTPException(status_code=400, detail=f"未配置 {provider.get('name') or provider['id']} 的 API Key，请在 API 设置中填写。")
    is_apimart = is_apimart_provider(provider)
    is_volcengine = is_volcengine_provider(provider)
    is_yuli = is_yuli_provider(provider)
    is_lingjing = is_lingjing_provider(provider)
    is_agnes = is_agnes_provider(provider, payload.model)
    volc_is_proxy = bool(is_volcengine and urllib.parse.urlparse(base_url).path.rstrip('/'))
    submit_urls = _svc.video_submit_url_candidates(provider, base_url, payload.model)
    submit_url = submit_urls[0]
    requested_model = selected_model(payload.model, 'agnes-video-v2.0' if is_agnes else 'veo3-fast')
    is_veo31 = is_apimart and is_apimart_veo31_model(requested_model)
    is_kling = _svc._main('is_kling_model')(requested_model)
    from app.services.image_transport import shared_tls_context
    if is_kling:
        try:
            async with _create_upstream_async_client(base_url, direct=load_upstream_direct(), timeout=VIDEO_POLL_TIMEOUT, verify=await shared_tls_context()) as kling_client:
                return await generate_kling_video(kling_client, payload, provider, base_url, requested_model)
        except httpx.HTTPStatusError as exc:
            text = exc.response.text
            raise HTTPException(status_code=exc.response.status_code, detail=f'可灵视频接口错误：{text}') from exc
        except httpx.HTTPError as exc:
            log_net_error(f'视频(可灵) 网络/TLS错误 model={requested_model}', exc)
            raise HTTPException(status_code=502, detail=f'请求可灵视频接口失败：{exc}') from exc
    if is_agnes:
        try:
            async with _create_upstream_async_client(base_url, direct=load_upstream_direct(), timeout=VIDEO_POLL_TIMEOUT, verify=await shared_tls_context()) as agnes_client:
                return await generate_agnes_video(agnes_client, payload, provider, base_url, requested_model)
        except httpx.HTTPStatusError as exc:
            text = exc.response.text
            raise HTTPException(status_code=exc.response.status_code, detail=f'Agnes 视频接口错误：{text}') from exc
        except httpx.HTTPError as exc:
            log_net_error(f'视频(Agnes) 网络/TLS错误 model={requested_model}', exc)
            raise HTTPException(status_code=502, detail=f'请求 Agnes 视频接口失败：{exc}') from exc
    if is_lingjing:
        try:
            async with _create_upstream_async_client(base_url, direct=load_upstream_direct(), timeout=VIDEO_POLL_TIMEOUT, verify=await shared_tls_context()) as lingjing_client:
                return await generate_lingjing_openai_video(lingjing_client, payload, provider, base_url, requested_model)
        except httpx.HTTPStatusError as exc:
            text = exc.response.text
            raise HTTPException(status_code=exc.response.status_code, detail=f'灵境 API 视频接口错误：{text}') from exc
        except httpx.HTTPError as exc:
            log_net_error(f'视频(灵境) 网络/TLS错误 model={requested_model}', exc)
            raise HTTPException(status_code=502, detail=f'请求灵境 API 视频接口失败：{exc}') from exc
    if is_soon_openrouter_video_model(provider, requested_model):
        try:
            async with _create_upstream_async_client(base_url, direct=load_upstream_direct(), timeout=VIDEO_POLL_TIMEOUT, verify=await shared_tls_context()) as soon_client:
                return await generate_soon_openrouter_video(soon_client, payload, provider, base_url, requested_model)
        except httpx.HTTPStatusError as exc:
            raise HTTPException(status_code=exc.response.status_code, detail=f'soon 视频接口错误：{exc.response.text}') from exc
        except httpx.HTTPError as exc:
            log_net_error(f'视频(soon openrouter) 网络/TLS错误 model={requested_model}', exc)
            raise HTTPException(status_code=502, detail=f'请求 soon 视频接口失败：{exc}') from exc
    if is_yuli and yuli_is_veo_openai_model(requested_model):
        try:
            async with _create_upstream_async_client(base_url, direct=load_upstream_direct(), timeout=VIDEO_POLL_TIMEOUT, verify=await shared_tls_context()) as yuli_client:
                return await generate_yuli_openai_video(yuli_client, payload, provider, base_url, requested_model)
        except httpx.HTTPStatusError as exc:
            text = exc.response.text
            raise HTTPException(status_code=exc.response.status_code, detail=f'上游视频接口错误：{text}') from exc
        except httpx.HTTPError as exc:
            log_net_error(f'视频(玉玉) 网络/TLS错误 model={requested_model}', exc)
            raise HTTPException(status_code=502, detail=f'请求上游视频接口失败：{exc}') from exc
    response = None
    submit_reason = ''
    try:
        async with _create_upstream_async_client(base_url, direct=load_upstream_direct(), timeout=VIDEO_POLL_TIMEOUT, verify=await shared_tls_context()) as client:
            if is_apimart:
                image_with_roles = []
                invalid_images = []
                video_payload = []
                invalid_videos = []
                for ref_url in payload.videos[:3]:
                    ref_url = str(ref_url or '').strip()
                    if not ref_url:
                        continue
                    normalized_video_url = await upload_video_for_apimart(client, provider, ref_url)
                    if valid_apimart_video_image_input(normalized_video_url):
                        video_payload.append(normalized_video_url)
                    else:
                        reason = normalized_video_url[4:] if isinstance(normalized_video_url, str) and normalized_video_url.startswith('ERR:') else _svc.apimart_video_reference_error(ref_url)
                        invalid_videos.append((ref_url, reason))
                if invalid_videos:
                    first_url, first_reason = invalid_videos[0]
                    sample = invalid_video_image_preview(first_url)
                    raise HTTPException(status_code=400, detail=f'输入视频无法转换为 APIMart 支持的格式：{sample}\n原因：{first_reason}')
                apimart_model = apimart_veo31_model(requested_model) if is_veo31 else ''
                if apimart_model == 'veo3.1-lite' and payload.images:
                    raise HTTPException(status_code=400, detail='veo3.1-lite 不支持图片输入，请改用 veo3.1-fast 或 veo3.1-quality。')
                image_limit = 0 if apimart_model == 'veo3.1-lite' else 3 if is_veo31 else 9
                for ref in payload.images[:image_limit]:
                    if not ref.url:
                        continue
                    role = str(ref.role or '').strip()
                    if not is_veo31 and role in {'first_frame', 'last_frame', 'reference_image'}:
                        up_url = await upload_image_for_apimart(client, provider, ref.url)
                        if valid_apimart_video_image_input(up_url):
                            image_with_roles.append({'url': up_url, 'role': role})
                        else:
                            reason = up_url[4:] if isinstance(up_url, str) and up_url.startswith('ERR:') else '未知错误'
                            invalid_images.append((ref.url, reason))
                image_payload = []
                if not image_with_roles:
                    for ref in payload.images[:image_limit]:
                        if not ref.url:
                            continue
                        up_url = await upload_image_for_apimart(client, provider, ref.url)
                        if valid_apimart_video_image_input(up_url):
                            image_payload.append(up_url)
                        else:
                            reason = up_url[4:] if isinstance(up_url, str) and up_url.startswith('ERR:') else '未知错误'
                            invalid_images.append((ref.url, reason))
                if payload.images and (not image_with_roles) and (not image_payload):
                    first_url, first_reason = invalid_images[0] if invalid_images else ('', '未知错误')
                    sample = invalid_video_image_preview(first_url)
                    raise HTTPException(status_code=400, detail=f'输入图片无法转换为视频接口支持的格式：{sample}\n原因：{first_reason}\n请确认本地文件存在且不超过 10MB；VEO3.1 需要图片是 APIMart 可访问的 http/https / asset:// / data URL。')
                if is_veo31:
                    model = apimart_model
                    body = {'prompt': payload.prompt, 'model': model, 'duration': apimart_veo31_duration(payload.duration), 'aspect_ratio': apimart_veo31_aspect(payload.aspect_ratio), 'resolution': apimart_veo31_resolution(payload.resolution)}
                    if image_payload and model != 'veo3.1-lite':
                        video_images = image_payload[:3]
                        if model == 'veo3.1-quality' and len(video_images) > 2:
                            video_images = video_images[:2]
                        body['image_urls'] = video_images
                        if len(video_images) == 2:
                            body['generation_type'] = 'frame'
                        elif len(video_images) >= 3 and model != 'veo3.1-quality':
                            body['generation_type'] = 'reference'
                    if model != 'veo3.1-lite':
                        body['official_fallback'] = False
                else:
                    body = {'prompt': payload.prompt, 'model': selected_model(payload.model, 'doubao-seedance-2.0'), 'duration': apimart_video_duration(payload.duration), 'size': apimart_video_size(payload.aspect_ratio or payload.size), 'resolution': payload.resolution or '480p'}
                    if image_with_roles and video_payload:
                        raise HTTPException(status_code=400, detail='APIMart Seedance 的 image_with_roles 不能和 video_urls 同时使用，请只保留图片首尾帧或参考视频其中一种。')
                    if image_with_roles:
                        body['image_with_roles'] = image_with_roles
                    elif image_payload:
                        body['image_urls'] = image_payload[:9]
                    if video_payload:
                        body['video_urls'] = video_payload
                    audio_payload = []
                    invalid_audios = []
                    for ref_url in (payload.audios or [])[:3]:
                        ref_url = str(ref_url or '').strip()
                        if not ref_url:
                            continue
                        normalized_audio_url = await upload_audio_for_apimart(client, provider, ref_url)
                        if valid_apimart_video_image_input(normalized_audio_url):
                            audio_payload.append(normalized_audio_url)
                        else:
                            reason = normalized_audio_url[4:] if isinstance(normalized_audio_url, str) and normalized_audio_url.startswith('ERR:') else '未知错误'
                            invalid_audios.append((ref_url, reason))
                    if invalid_audios:
                        first_url, first_reason = invalid_audios[0]
                        raise HTTPException(status_code=400, detail=f'参考音频无法转换为 APIMart 支持的地址：{invalid_video_image_preview(first_url)}\n原因：{first_reason}')
                    if audio_payload:
                        body['audio_urls'] = audio_payload
                    if payload.trusted_asset:
                        img_count = len(body.get('image_urls') or []) or len(image_with_roles)
                        body['prompt'] = apply_trusted_asset_prompt_index(body['prompt'], img_count, len(video_payload), len(audio_payload))
                    if payload.seed is not None:
                        body['seed'] = payload.seed
                    if payload.return_last_frame:
                        body['return_last_frame'] = True
                    if payload.generate_audio:
                        body['generate_audio'] = True
            elif is_volcengine and (not volc_is_proxy):
                text = str(payload.prompt or '').strip()
                volc_model = selected_model(payload.model, 'doubao-seedance-2-0-fast-260128')
                body = {'model': volc_model, 'content': [{'type': 'text', 'text': text}]}
                body['duration'] = volcengine_video_duration(payload.duration)
                if payload.aspect_ratio:
                    body['ratio'] = payload.aspect_ratio
                resolution = volcengine_video_resolution(payload.resolution)
                if resolution:
                    body['resolution'] = resolution
                if payload.watermark:
                    body['watermark'] = True
                if payload.generate_audio:
                    body['generate_audio'] = True
                if canvas_video_camera_fixed(payload):
                    body['camerafixed'] = True
                image_like_urls = set()
                frame_roles_used = {'first_frame': False, 'last_frame': False}
                volc_video_count = 0

                def append_volcengine_image(url: str, role: str):
                    if role in {'first_frame', 'last_frame'}:
                        if frame_roles_used.get(role):
                            return False
                        frame_roles_used[role] = True
                    elif role != 'reference_image':
                        return False
                    body['content'].append({'type': 'image_url', 'image_url': {'url': url}, 'role': role})
                    image_like_urls.add(url)
                    return True
                for ref in payload.images[:9]:
                    url = _svc.volcengine_media_reference_url(ref.url, max_image_size=1536)
                    if not url:
                        continue
                    role = volcengine_content_role(ref.role, 'image')
                    if role in {'first_frame', 'last_frame'}:
                        append_volcengine_image(url, role)
                    elif payload.multimodal:
                        append_volcengine_image(url, 'reference_image')
                    elif not frame_roles_used['first_frame']:
                        append_volcengine_image(url, 'first_frame')
                for url in (payload.videos or [])[:3]:
                    text_url = str(url or '').strip()
                    if not text_url:
                        continue
                    media_url = _svc.volcengine_media_reference_url(text_url, max_image_size=1536 if looks_like_image_media_url(text_url) else None)
                    if not media_url:
                        continue
                    if media_url in image_like_urls or looks_like_image_media_url(media_url):
                        append_volcengine_image(media_url, 'reference_image' if payload.multimodal else 'first_frame')
                        continue
                    video_items = await _svc.volcengine_video_reference_content_items(media_url)
                    body['content'].extend(video_items)
                    volc_video_count += 1
                for url in (payload.audios or [])[:3]:
                    duration = _svc.probe_local_audio_duration_seconds(url)
                    if duration is not None and (duration < 1.8 or duration > 15.2):
                        raise HTTPException(status_code=400, detail=f'参考音频时长 {duration:.2f} 秒超出范围：方舟 Seedance 参考音频要求在 1.8 ~ 15.2 秒之间，请裁剪后再插入。')
                    audio_url = _svc.media_adapter_data_url(url, 'audio')
                    if not audio_url:
                        continue
                    body['content'].append({'type': 'audio_url', 'audio_url': {'url': audio_url}, 'role': volcengine_content_role('', 'audio')})
                if payload.trusted_asset and body['content'] and (body['content'][0].get('type') == 'text'):
                    body['content'][0]['text'] = apply_trusted_asset_prompt_index(body['content'][0].get('text') or '', len(image_like_urls), volc_video_count, 0)
                if payload.seed is not None:
                    body['seed'] = payload.seed
            elif is_yuli:
                yuli_images = []
                for ref in payload.images[:3]:
                    ref_url = str(getattr(ref, 'url', '') or '').strip()
                    if not ref_url:
                        continue
                    if ref_url.startswith('http://') or ref_url.startswith('https://'):
                        yuli_images.append(ref_url)
                    else:
                        data_url = _svc._main('reference_to_data_url')(ref.dict(), max_size=1536)
                        if data_url:
                            yuli_images.append(data_url)
                prompt_text = str(payload.prompt or '')
                body = {'model': selected_model(payload.model, 'veo3.1-fast'), 'prompt': prompt_text, 'enhance_prompt': bool(payload.enhance_prompt)}
                if yuli_images:
                    body['images'] = yuli_images
                ratio = str(payload.aspect_ratio or '').strip()
                if ratio in {'16:9', '9:16'}:
                    body['aspect_ratio'] = ratio
                if payload.enable_upsample:
                    body['enable_upsample'] = True
            else:
                unified_format = _svc._main('is_unified_format_video_model')(requested_model)
                if unified_format:
                    body = {'prompt': payload.prompt, 'model': requested_model}
                    ratio = str(payload.aspect_ratio or '').strip()
                    if ratio and ratio != 'adaptive':
                        body['aspect_ratio'] = ratio
                    if payload.duration:
                        body['duration'] = payload.duration
                    if payload.resolution:
                        body['resolution'] = payload.resolution
                    if payload.watermark:
                        body['watermark'] = payload.watermark
                    if payload.seed is not None:
                        body['seed'] = payload.seed
                    if payload.generate_audio:
                        body['generate_audio'] = True
                    if payload.enhance_prompt:
                        body['enhance_prompt'] = True
                    if payload.enable_upsample:
                        body['enable_upsample'] = True
                    if canvas_video_camera_fixed(payload):
                        body['camerafixed'] = True
                    if payload.return_last_frame:
                        body['return_last_frame'] = True
                    image_payload = []
                    for ref in payload.images:
                        if ref.url:
                            image_payload.append(_svc._main('reference_to_data_url')(ref.dict(), max_size=1536))
                    if image_payload:
                        body['images'] = image_payload
                    video_payload = [_svc.media_adapter_data_url(value, 'video') for value in payload.videos or [] if str(value or '').strip()]
                    if video_payload:
                        body['videos'] = video_payload
                else:
                    image_payload = []
                    for ref in payload.images:
                        if ref.url:
                            image_payload.append(_svc._main('reference_to_data_url')(ref.dict(), max_size=1536))
                    video_payload = [_svc.media_adapter_data_url(value, 'video') for value in payload.videos or [] if str(value or '').strip()]
                    audio_payload = [_svc.media_adapter_data_url(value, 'audio') for value in payload.audios or [] if str(value or '').strip()]
                    body = {'prompt': payload.prompt, 'model': selected_model(payload.model, 'veo3-fast'), 'duration': payload.duration, 'width': payload.width, 'height': payload.height, 'watermark': payload.watermark, 'quality': payload.quality, 'media_type': payload.media_type}
                    if payload.aspect_ratio:
                        body['aspect_ratio'] = payload.aspect_ratio
                        body['ratio'] = payload.aspect_ratio
                    if payload.size:
                        body['size'] = payload.size
                    if payload.resolution:
                        body['resolution'] = payload.resolution
                    if image_payload:
                        body['images'] = image_payload
                    if video_payload:
                        body['videos'] = video_payload
                    if audio_payload:
                        body['audios'] = audio_payload
                    if payload.enhance_prompt:
                        body['enhance_prompt'] = True
                    if payload.enable_upsample:
                        body['enable_upsample'] = True
                    if payload.seed is not None:
                        body['seed'] = payload.seed
                    if canvas_video_camera_fixed(payload):
                        body['camerafixed'] = True
                    if payload.return_last_frame:
                        body['return_last_frame'] = True
                    if payload.generate_audio:
                        body['generate_audio'] = True
            def unknown_video_submission(diagnostic=''):
                error = HTTPException(status_code=502, detail={
                    'code': 'video_submission_unknown',
                    'message': ('无法确认上游是否已接收视频任务，可能已扣费；系统不会自动重发，请先核对服务商任务。'
                                + (f' {diagnostic}' if diagnostic else '')),
                    'submission_unknown': True,
                })
                error.submission_unknown = True
                return error

            # #544：只有明确未发送或无接受凭据的路由缺失才可换路径，损坏的回执不能当作未扣费。
            submit_headers = _svc._main('api_headers')(provider=provider, model=requested_model)
            auth = submit_headers.get('Authorization', '')
            sensitive = (*sensitive_provider_values(provider), api_key, auth,
                         auth.partition(' ')[2], submit_headers.get('x-goog-api-key', ''))
            accepted_statuses = VIDEO_TASK_SUCCESS_STATUSES | {'ACCEPTED', 'SUBMITTED', 'PENDING', 'QUEUED', 'PROCESSING', 'RUNNING', 'IN_PROGRESS'}
            for idx, submit_url in enumerate(submit_urls):
                has_fallback = idx + 1 < len(submit_urls)
                try:
                    response = await client.post(submit_url, headers=submit_headers, json=body)
                except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
                    if has_fallback:
                        continue
                    raise
                except httpx.RequestError as exc:
                    raise unknown_video_submission() from exc
                endpoint_missing = response.status_code in (404, 405)
                malformed_reply = False
                try:
                    raw = response.json()
                except (json.JSONDecodeError, UnicodeDecodeError):
                    malformed_reply = response.text.lstrip().startswith(('{', '['))
                    raw = None
                task_id = (extract_task_id(raw) or raw.get('id')) if isinstance(raw, dict) else None
                outputs = video_output_urls(raw)
                if (response.is_success or endpoint_missing) and (task_id or outputs):
                    break

                envelopes = list(_video_reply_envelopes(raw))
                statuses = {str(item.get(key) or '').strip().upper() for item in envelopes for key in ('status', 'task_status')}
                task_evidence = task_id or any(item.get(key) for item in envelopes
                    for key in ('task_id', 'taskId', 'submit_id', 'video_id', 'videoId', 'id'))
                accepted = task_evidence or outputs or statuses.intersection(accepted_statuses)
                submit_reason = _video_submit_reason(response, raw, envelopes, sensitive)
                diagnostic = f'上游响应（HTTP {response.status_code}）' + (f'：{submit_reason}' if submit_reason else '。')
                if not accepted and statuses.intersection(VIDEO_TASK_FAILURE_STATUSES):
                    failure = _video_submit_response_failure(response, raw, (payload.prompt, *sensitive))
                    raise _with_video_submit_failure(
                        HTTPException(status_code=502, detail=f'上游明确拒绝了视频任务。{diagnostic}'), failure,
                    )
                if endpoint_missing and not (malformed_reply or accepted):
                    if has_fallback:
                        continue
                    _raise_video_submit_status(response, provider, payload.prompt)
                if not endpoint_missing and response.is_client_error and response.status_code != 408:
                    if not accepted:
                        _raise_video_submit_status(response, provider, payload.prompt)
                    response.raise_for_status()
                raise unknown_video_submission(diagnostic)

            poll_urls = None
            if task_id:
                try:
                    poll_urls = _video_poll_urls(provider, base_url, task_id, submit_url)
                except ValueError as exc:
                    if not outputs:
                        raise unknown_video_submission(f'{exc}。') from exc
            if poll_urls and on_provider_task is not None:
                try:
                    # #82/#544：只有统一格式路径具备可验证的取回绑定；可灵/RunningHub 等专属适配器尚未接入。
                    await on_provider_task({
                        'provider_id': str(provider.get('id') or ''),
                        'provider_name': str(provider.get('name') or ''),
                        'model': requested_model,
                        'task_id': str(task_id),
                        'binding': _video_receipt_binding(provider, requested_model, submit_url, poll_urls),
                        'submitted_at': int(time.time() * 1000),
                    })
                except Exception:
                    # A sibling GET must not start while its accepted ID is only in memory.
                    if VIDEO_BATCH_RECEIPT_REQUIRED.get():
                        raise
                    # 单条路径的元数据持久化失败不阻断生成主流程。
            result = raw
            if poll_urls and not outputs:
                result = await wait_for_video_task(client, provider, task_id, submit_url, poll_urls=poll_urls)
            urls = video_output_urls(result)
            if not urls:
                raise HTTPException(status_code=502, detail=f'视频生成成功但没有返回视频：{result}')
            local_urls = [await _svc._main('save_remote_video_to_output')(url) for url in urls]
            return {'videos': local_urls, 'task_id': task_id, 'raw': result}
    except httpx.HTTPStatusError as exc:
        text = submit_reason if exc.response is response else exc.response.text
        try:
            requested_model = body.get('model', '') or payload.model or ''
        except NameError:
            requested_model = payload.model or ''
        provider_name = provider.get('name') or provider['id']
        valid_models_match = re.search('not in\\s*\\[([^\\]]+)\\]', text)
        if valid_models_match:
            valid_models = [m.strip() for m in valid_models_match.group(1).split(',') if m.strip()]
            sample = valid_models[:30]
            more = f'（共 {len(valid_models)} 个，仅显示前 {len(sample)} 个）' if len(valid_models) > len(sample) else ''
            hint = f"上游「{provider_name}」不识别模型「{requested_model}」。\n\n上游支持的视频模型清单{more}：\n  {', '.join(sample)}\n\n请到「API 设置」里把视频模型改成上面列表中的一个。"
            raise HTTPException(status_code=exc.response.status_code, detail=hint) from exc
        if 'channel not found' in text or 'model_not_found' in text:
            hint = f"上游「{provider_name}」识别了模型「{requested_model}」，但你的 API Key 账号下**没有该模型的可用通道**。\n\n原因：你的账号没开通这个模型的访问权限（付费/订阅相关）。\n\n解决方法：\n  1. 登录 {provider.get('base_url') or '上游平台'} 控制台，开通该模型 / 充值；\n  2. 或在「API 设置」里把视频模型改成你账号已开通的型号（如 veo3-fast / veo2-fast / sora-2 等）。"
            raise HTTPException(status_code=exc.response.status_code, detail=hint) from exc
        if 'text.duration' in text or 'specified duration is not supported' in text:
            hint = f'上游「{provider_name}」模型「{requested_model}」不支持当前时长参数。\n\n不同视频模型支持的时长不一样；如果选择了模型不支持的时长，上游可能报错，也可能自动按平台默认时长生成，例如 5 秒。\n\n请把视频时长切回该模型支持的值，或改用支持更长时长的视频模型。'
            raise HTTPException(status_code=exc.response.status_code, detail=hint) from exc
        if 'audio duration' in text.lower():
            too_long = 'less than or equal' in text.lower() or '15.2' in text
            bound_hint = '太长（超过 15.2 秒）' if too_long else '太短（不足 1.8 秒）'
            hint = f'上游「{provider_name}」模型「{requested_model}」拒绝了参考音频：时长{bound_hint}。\n\n方舟 Seedance 的参考音频时长必须在 1.8 ~ 15.2 秒之间，请把音频裁剪到这个区间后再作为参考音频输入。'
            raise HTTPException(status_code=exc.response.status_code, detail=hint) from exc
        if 'inputimagesensitivecontentdetected' in text.lower() or 'privacyinformation' in text.lower() or 'may contain real person' in text.lower():
            hint = f'上游「{provider_name}」拦截了输入参考图，原因是图片里可能包含真人身份/隐私信息。\n\n这不是代码协议错误，而是火山视频模型的内容安全策略。\n\n建议你这样处理：\n  1. 改用非真人参考图，例如插画、AI 头像、商品图、场景图；\n  2. 先把真人脸做模糊、遮挡、裁掉，或转成明显的二次元/插画风；\n  3. 如果只是想做文生视频，先去掉参考图只保留文字提示词测试。'
            raise HTTPException(status_code=exc.response.status_code, detail=hint) from exc
        raise HTTPException(status_code=exc.response.status_code, detail=f'上游视频接口错误：{text}') from exc
    except httpx.HTTPError as exc:
        log_net_error(f"视频 网络/TLS错误 provider={provider.get('id')} model={payload.model}", exc)
        raise HTTPException(status_code=502, detail=f'请求上游视频接口失败：{exc}') from exc

def copy_project_media_to_global_library(project_id: str, asset_id: str, *, store_call=None, upload_root=None) -> Dict[str, Any]:
    # A library switch must not change the destination or metadata of an in-flight copy (#518).
    root = Path(_svc._main('LOCAL_UPLOAD_DIR') if upload_root is None else upload_root)
    if store_call is None:
        store_call = _svc._main('project_store_call')
    record = store_call('media_record', project_id, asset_id)
    with open(record['path'], 'rb') as source_handle:
        prefix = source_handle.read(_MEDIA_PROBE_BYTES)
        extension = _MEDIA_EXTENSIONS.get(_sniff_media_type(prefix))
        if extension is None:
            raise ProjectStoreError('该媒体类型不能保存到全局资源库')
        base = os.path.splitext(os.path.basename(str(record.get('name') or 'project-media')))[0]
        base = re.sub('[^0-9A-Za-z一-鿿._-]+', '_', base).strip('_') or 'project-media'
        filename = f'up_{uuid.uuid4().hex[:12]}_{base[:60]}{extension}'
        root.mkdir(parents=True, exist_ok=True)
        destination = root / filename
        temporary = root / f'.{filename}.{uuid.uuid4().hex}.tmp'
        try:
            with temporary.open('wb') as destination_handle:
                destination_handle.write(prefix)
                shutil.copyfileobj(source_handle, destination_handle, length=1024 * 1024)
                destination_handle.flush()
                os.fsync(destination_handle.fileno())
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)
    return _svc._local_upload_item(filename, upload_root=root)

def smart_group_export_folder(folder: str, group_name: str) -> str:
    text = str(folder or '').strip()
    if text:
        path = os.path.abspath(os.path.expanduser(text))
    else:
        stamp = time.strftime('%Y%m%d-%H%M%S')
        safe_group = sanitize_export_filename(group_name or 'group', 'group')
        path = os.path.abspath(os.path.join(_svc._main('OUTPUT_DIR'), 'smart-groups', f'{safe_group}-{stamp}'))
    os.makedirs(path, exist_ok=True)
    return path

async def caption_image_with_provider(abs_path, prompt, provider_id, model, ms_model=''):
    # #381（接 #349）：描述/分类这类新建请求允许没指定（按主平台走），但不允许认不出还继续。
    llm_provider = _svc._main('get_api_provider_required')(provider_id) if provider_id not in ('modelscope',) else {}
    if is_codex_provider(llm_provider):
        resolved_model = selected_model(model, (llm_provider.get('chat_models') or CODEX_DEFAULT_CHAT_MODELS)[0])
        payload = CanvasLLMRequest(message=(prompt or '描述图片').strip() or '描述图片', provider=provider_id or 'codex', model=resolved_model, images=[abs_path])
        text, _raw = await _svc.codex_chat_text(payload, [])
        return (text, resolved_model)
    if is_gemini_cli_provider(llm_provider):
        resolved_model = selected_model(model, (llm_provider.get('chat_models') or GEMINI_CLI_DEFAULT_CHAT_MODELS)[0])
        payload = CanvasLLMRequest(message=(prompt or '描述图片').strip() or '描述图片', provider=provider_id or 'gemini-cli', model=resolved_model, images=[abs_path])
        text, _raw = await _svc.gemini_cli_chat_text(payload, [])
        return (text, resolved_model)
    chat_base, chat_hdrs, resolved_model = _svc._main('resolve_chat_provider')(provider_id, model, ms_model, need_vision=True)
    is_apimart = is_apimart_provider(llm_provider)
    prompt_text = (prompt or '描述图片').strip() or '描述图片'
    data_url = image_path_to_data_url(abs_path, max_size=1024)
    messages = [{'role': 'user', 'content': [{'type': 'text', 'text': prompt_text}, {'type': 'image_url', 'image_url': {'url': data_url}}]}]
    raw = None
    try:
        async with _create_upstream_async_client(chat_base, direct=load_upstream_direct(), timeout=AI_REQUEST_TIMEOUT) as client:
            req_body = {'model': resolved_model, 'messages': messages}
            if is_apimart:
                req_body['stream'] = False
            response = await client.post(f'{chat_base}/chat/completions', headers=chat_hdrs, json=req_body)
            response.raise_for_status()
            raw = response.json()
    except httpx.HTTPStatusError as exc:
        body = exc.response.text or ''
        friendly = friendly_chat_error_detail(body, resolved_model, llm_provider)
        raise HTTPException(status_code=exc.response.status_code, detail=friendly or f'上游接口错误：{body}') from exc
    except httpx.HTTPError as exc:
        log_net_error(f'对话 网络/TLS错误 provider={llm_provider} model={resolved_model}', exc)
        raise HTTPException(status_code=502, detail=f'请求上游接口失败：{exc}') from exc
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f'解析上游响应失败：{exc}') from exc
    text = text_from_chat_response(raw).strip() if isinstance(raw, dict) else ''
    return (text or '接口返回了空回复。', resolved_model)
