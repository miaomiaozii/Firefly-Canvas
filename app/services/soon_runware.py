"""#680：soon 的 Runware 通道，只服务 Nano Banana 3。

soon 上架自有 Nano Banana 3 之前的过渡方案，届时整块删除；不扩成通用 Runware 框架。
重复 POST 会新建一次计费生成，所以 taskUUID 必须先落盘，之后只允许查询。
"""
from __future__ import annotations

import asyncio
import base64
import io
import logging
import re
import uuid
from contextlib import asynccontextmanager
from contextvars import ContextVar
from decimal import Decimal

import httpx
from fastapi import HTTPException
from PIL import Image

from app.core import effective_image_request_mode, extract_image, extract_images, parse_size_pair, strip_auth_scheme
from app.services import generation
from firefly_generation import SOON_RUNWARE_NB3_MODEL, is_soon_runware_nb3_route

from .generation_failures import (
    Failure, ImageSubmitNotSent, MultipartSizeFailure, SoonH3SubmitRejected, has_image_acceptance_evidence,
    mark_accepted, openai_image_submit_boundary, redact_failure_detail,
)
from .image_request_budget import SOON_BODY_LOCAL_BYTES
from .image_transport import shared_tls_context
from .media import _generation_reference_value, generation_reference_bytes
from .model_specs import load_specs

RUNWARE_SUBMIT_OBSERVER = ContextVar('runware_submit_observer', default=None)

ORIGIN = 'https://api.soonstudio.ai'
AIR = 'google:gemini-nano-banana@3'
_CHANNEL = {'x-studio-channel-group': 'runware'}
_OUTPUT_FORMATS = {'png': 'PNG', 'jpeg': 'JPG', 'webp': 'WEBP'}
# 提交结果不确定时上游可能晚几拍才建好任务；连续查不到这么多次才停，停了仍可手动取回。
_MISSING_LIMIT = 6


class RunwareCosts:
    """#689: one billed request per slot, even across repeated GETs and multiple images."""

    def __init__(self, prior, count):
        self.count = count
        saved = prior.get('cost_by_slot') if prior.get('cost_channel') == 'soon_runware' else None
        self.costs = {str(i): saved[str(i)] for i in range(count)
                      if isinstance(saved, dict) and self._valid(saved.get(str(i)))}

    @staticmethod
    def _valid(value):
        return type(value) in (int, float) and 0 <= value <= 2**53 - 1

    def observe(self, index, slot, raw):
        if (slot.get('soon_runware') and slot.get('task_id') and isinstance(raw, dict)
                and raw.get('request_id') == slot['task_id'] and self._valid(raw.get('cost'))):
            self.costs[str(index)] = raw['cost']

    def fields(self):
        if not self.costs:
            return {}
        # The response does not establish a currency. A partial amount isn't the task total.
        fields = {'cost_channel': 'soon_runware', 'cost_by_slot': self.costs.copy()}
        if len(self.costs) == self.count:
            fields['cost'] = float(sum(Decimal(str(value)) for value in self.costs.values()))
        return fields


class SoonRunwareSubmitRejected(SoonH3SubmitRejected):
    """网关在受理前明确拒绝。

    继承 H3 的拒绝类型，让记账和重试策略沿用同一套「未提交、未扣费」处理。
    """

    def failure_policy(self, detail):
        standard = super().failure_policy(detail)
        if standard.code == 'QUOTA_EXHAUSTED' or self.upstream_status == 401:
            return Failure(standard.code, detail, standard.hint)
        if self.upstream_status == 403:
            return Failure(standard.code, detail, '已暂停剩余生成；请检查服务商权限或渠道。')
        if self.upstream_status in (400, 422):
            return Failure(standard.code, detail, '请按服务商返回的原因检查请求参数。')
        if self.upstream_status == 413:
            return Failure('UPSTREAM_REJECTED', detail, '请减少参考图数量，或换用更小的参考图。')
        return Failure('UPSTREAM_REJECTED', detail, '请按服务商返回的原因处理，或联系服务商。')


def runware_nb3_matches(provider, model):
    return (is_soon_runware_nb3_route(provider, model)
            and effective_image_request_mode(provider, str(model or '').strip()) == 'openai')


def _nb3_spec():
    return load_specs()['image_models'][SOON_RUNWARE_NB3_MODEL]


def runware_nb3_background_prices():
    return dict(_nb3_spec()['parameters']['background']['estimated_usd']['transparent'])


def _nb3_geometry(size, parameters):
    """返回 (尺寸, 比例, 档位)。

    宽高只能取 schema 的固定枚举；显式尺寸与所选档位或比例矛盾时拒绝，避免按另一档计费。
    """
    table = _nb3_spec()['size_table']

    def invalid():
        return HTTPException(status_code=400, detail=(
            f"Nano Banana 3 只支持固定尺寸：比例 {'、'.join(table['1k'])}，分辨率 1K/2K/4K，"
            '且像素尺寸须与所选比例、分辨率一致。'))

    ratio, tier, size = (str(value or '').strip().lower() for value in (
        parameters.get('aspect_ratio'), parameters.get('resolution'), size))
    ratio, tier, size = ('' if value == 'auto' else value for value in (ratio, tier, size))
    width, height = parameters.get('width'), parameters.get('height')
    if size:
        pair = parse_size_pair(size)
        if not all(pair) or any(value is not None and value != parsed for value, parsed in zip((width, height), pair)):
            raise invalid()
        width, height = pair
    if width is None and height is None:
        tier, ratio = tier or '1k', ratio or '1:1'
        value = table.get(tier, {}).get(ratio)
        if not value:
            raise invalid()
        return value, ratio, tier
    wanted = f'{width}x{height}'
    for row_tier, row in table.items():
        for row_ratio, value in row.items():
            if value == wanted and tier in ('', row_tier) and ratio in ('', row_ratio):
                return value, row_ratio, row_tier
    raise invalid()


def _background_error(message, parameters):
    return HTTPException(status_code=400, detail={
        'code': 'incompatible_image_parameters', 'message': message, 'incompatible_parameters': parameters,
    })


def runware_nb3_transparent(background, output_format=''):
    """返回是否请求了透明背景；取值非法或与格式冲突时 400 并点名参数。"""
    value = str(background or '').strip().lower()
    if value in ('', 'default'):
        return False
    if value != 'transparent':
        raise _background_error('背景只能选择默认或透明。', ['background'])
    # #703 / ADR 0006：JPEG 没有 alpha 通道；只拒绝，不替用户改格式。
    if str(output_format or '').strip().lower() in ('jpeg', 'jpg'):
        raise _background_error('透明背景需要 PNG 或 WebP 输出，JPEG 不支持透明。请改选输出格式。',
                                ['background', 'output_format'])
    return True


def runware_nb3_wire_fields(size, parameters):
    output_format = str(parameters.get('output_format') or 'png').strip().lower()
    output_format = 'jpeg' if output_format == 'jpg' else output_format
    if output_format not in _OUTPUT_FORMATS:
        raise HTTPException(status_code=400, detail='Nano Banana 3 仅支持 PNG、JPEG、WebP 输出。')
    transparent = runware_nb3_transparent(parameters.get('background'), output_format)
    size, ratio, tier = _nb3_geometry(size, parameters)
    wire = {'size': size, 'aspect_ratio': ratio, 'resolution': tier, 'output_format': output_format}
    return {**wire, 'background': 'transparent'} if transparent else wire


def _nb3_json(response):
    try:
        return response.json()
    except ValueError:
        return None


def _nb3_error_items(body):
    """兼容 Runware 原生的 {errors:[...]} 与 soon 网关的 {error:{...}}。"""
    if not isinstance(body, dict):
        return []
    errors = body.get('errors')
    items = [item for item in errors if isinstance(item, dict)] if isinstance(errors, list) else []
    error = body.get('error')
    if isinstance(error, dict):
        items.append(error)
    elif isinstance(error, str):
        items.append({'message': error})
    elif not items and body.get('message'):
        items.append(body)
    return items


def _nb3_reason(items, sensitive):
    # 只取已知的说明字段；整段回包可能回显提示词、参考图或签名地址。
    reasons = []
    for item in items[:4]:
        message = next((item[key].strip() for key in ('message', 'code', 'type')
                        if isinstance(item.get(key), str) and item[key].strip()), '')
        if not message:
            continue
        parameter = item.get('parameter')
        prefix = f'{parameter}: ' if isinstance(parameter, str) and parameter else ''
        reasons.append(redact_failure_detail(prefix + message, sensitive=sensitive))
    return '；'.join(reasons)


def _nb3_submit_rejection(response, sensitive):
    status = response.status_code
    # 408/409/425/429 与 5xx 证明不了没有受理：按不确定处理，只查原 taskUUID。
    if not 400 <= status < 500 or status in (408, 409, 425, 429):
        return None
    body = _nb3_json(response)
    if has_image_acceptance_evidence(body) or (isinstance(body, dict) and body.get('data')):
        return None
    items = _nb3_error_items(body)
    # 在脱敏前判断余额：长错误码会被脱敏规则抹掉。
    balance = status == 402 or any(
        isinstance(value, str) and re.search(
            r'insufficient[ _-]?(?:balance|funds|credits?|quota)|quota[ _-]?(?:exceeded|exhausted)|'
            r'balance[ _-]?(?:insufficient|exhausted)|payment[ _-]?required|no[ _-]funds|余额不足|额度用尽|配额不足',
            value, re.I)
        for item in items for value in (item.get('code'), item.get('type'), item.get('message')))
    title = '参考图总量过大' if status == 413 else '服务商拒绝了请求'
    reason = _nb3_reason(items, sensitive) or '服务商拒绝了提交。'
    return SoonRunwareSubmitRejected(f'{title}（HTTP {status}）：{reason}', status=status,
                                     balance_rejection=balance, sensitive=sensitive)


_LOG_CODE = re.compile(r'[A-Za-z][A-Za-z_.]{0,63}')


def _nb3_log_submit(task_uuid, outcome, sensitive):
    """#681：POST 只发一次，事后分清「上游没建任务」和「建了查不到」只能靠这一行。

    只记 taskUUID 前 8 位、状态码或异常类型、错误码；回包和提示词可能回显参考图、签名地址或密钥。
    """
    codes = []
    if isinstance(outcome, httpx.Response):
        status = outcome.status_code
        kind = f'{status // 100}xx'
        for item in _nb3_error_items(_nb3_json(outcome))[:4]:
            code = next((item[key].strip() for key in ('code', 'type')
                         if isinstance(item.get(key), str) and item[key].strip()), '')
            # 通用脱敏会抹掉 20 位以上的串，invalidPositivePromptLength 这类错误码也在其中；
            # 纯字母的错误码不像凭据，原样保留，其余照常脱敏。
            if code and not (_LOG_CODE.fullmatch(code)
                             and not any(isinstance(s, str) and s and s in code for s in sensitive)):
                code = redact_failure_detail(code, sensitive=sensitive)[:64]
            if code:
                codes.append(code)
    else:
        status = type(outcome).__name__
        if isinstance(outcome, ImageSubmitNotSent):
            kind, status = 'not_sent', type(outcome.__context__ or outcome).__name__
        elif isinstance(outcome, asyncio.CancelledError):
            kind = 'cancelled'
        elif isinstance(outcome, httpx.TimeoutException):
            kind = 'timeout'
        else:
            kind = 'transport'
    level = logging.INFO if kind == '2xx' and not codes else logging.WARNING
    generation.logger.log(level, 'Runware NB3 submit task=%s %s status=%s codes=%s',
                          task_uuid[:8], kind, status, ','.join(codes) or '-')


def _nb3_classify(body, task_uuid, *, sensitive=(), submitted=False):
    """返回 (completed|failed|running|unrecognized, 结果或失败原因)。"""
    if not isinstance(body, dict):
        return 'unrecognized', None
    status = str(body.get('status') or '').strip().lower()
    # soon 前端按顶层 status 轮询；网关若再包一层 data 对象也要能读。
    if isinstance(body.get('data'), dict):
        body = body['data']
        status = str(body.get('status') or status).strip().lower()

    def owned(key):
        values = body.get(key)
        return [item for item in values if isinstance(item, dict) and item.get('taskUUID') in (None, task_uuid)
                ] if isinstance(values, list) else []

    items, errors = owned('data'), owned('errors')
    status = status or next((str(item['status']).strip().lower() for item in items if item.get('status')), '')
    if status in ('processing', 'unknown'):
        return 'running', None
    images = []
    for item in items:
        if url := item.get('imageURL') or item.get('imageDataURI'):
            images.append({'url': url})
        elif data := item.get('imageBase64Data'):
            images.append({'b64_json': data})
    result = {'images': images, 'request_id': task_uuid,
              'cost': next((item['cost'] for item in items if item.get('cost') is not None), None)}
    # partial/error 带图时图已生成且可能已计费，照收。
    if images and extract_images({'images': images}):
        return 'completed', result
    failed = status == 'error' or (status == 'partial' and errors) or (
        not status and any(submitted or item.get('taskUUID') == task_uuid for item in errors))
    if failed:
        return 'failed', _nb3_reason(errors or _nb3_error_items(body), sensitive) or '服务商明确返回任务失败。'
    # 异步受理回执只有 taskType/taskUUID，没有状态。
    return ('running', None) if not status and items else ('unrecognized', None)


def _nb3_failed(reason, task_uuid):
    error = HTTPException(status_code=502, detail=f'Nano Banana 3 生成失败：{reason}')
    error.provider_confirmed_failure = True
    error.upstream_task_id = task_uuid
    return error


def _nb3_unknown(task_uuid):
    error = HTTPException(status_code=504, detail='无法确认 Nano Banana 3 任务是否完成，可能已扣费；系统不会自动重发。')
    error.submission_unknown = True
    error.upstream_task_id = task_uuid
    return error


async def runware_nb3_query(client, task_uuid, headers, *, sensitive=()):
    """对原任务做一次只读查询；返回 (结论, 结果或失败原因, Retry-After 秒数)。"""
    try:
        response = await client.get(f'{ORIGIN}/runware/requests/{task_uuid}', follow_redirects=False,
                                    headers={'Authorization': headers['Authorization'], **_CHANNEL})
    except httpx.HTTPError:
        return 'retry', None, None
    status = response.status_code
    if status >= 500 or status in (408, 425, 429):
        try:
            return 'retry', None, generation._retry_after_seconds(response)
        except OSError:
            return 'retry', None, None
    if status == 404:
        return 'missing', None, None
    body = _nb3_json(response)
    if status >= 300:
        # 鉴权、权限类错误证明不了任务失败；只有指名本任务的参数错误才算终态。
        items = [item for item in _nb3_error_items(body) if item.get('taskUUID') == task_uuid]
        if status in (400, 422) and items:
            return 'failed', _nb3_reason(items, sensitive), None
        return 'denied', None, None
    if body is None:
        return 'retry', None, None
    return (*_nb3_classify(body, task_uuid, sensitive=sensitive), None)


async def runware_nb3_poll(client, task_uuid, headers, *, sensitive=(), progress_callback=None):
    budget = asyncio.timeout(generation.RESPONSES_POLL_MAX_SECONDS)
    missing = unrecognized = 0
    delay = generation.RESPONSES_POLL_INTERVAL
    try:
        async with budget:
            while True:
                await asyncio.sleep(delay)
                outcome, value, retry_after = await runware_nb3_query(client, task_uuid, headers, sensitive=sensitive)
                if outcome == 'completed':
                    return value
                if outcome == 'failed':
                    raise _nb3_failed(value, task_uuid)
                if outcome == 'missing':
                    missing += 1
                elif outcome != 'retry':
                    missing = 0
                unrecognized = unrecognized + 1 if outcome == 'unrecognized' else 0
                if (outcome == 'denied' or missing >= _MISSING_LIMIT
                        or unrecognized >= generation.IMAGE_TASK_UNKNOWN_TERMINAL_AFTER):
                    break
                delay = generation.RESPONSES_POLL_INTERVAL
                if retry_after is not None:
                    delay = max(delay, min(30.0, retry_after))
                if callable(progress_callback):
                    try:
                        progress_callback('provider_generating')
                    except Exception:
                        pass
    except TimeoutError:
        if not budget.expired():
            raise
    raise _nb3_unknown(task_uuid)


@asynccontextmanager
async def _nb3_client(provider, phase):
    async with generation._create_image_transport_client(
        provider, client_factory=httpx.AsyncClient, phase_tag=phase, max_upload_retries=0,
        timeout=generation.AI_REQUEST_TIMEOUT, target_url=ORIGIN, direct=generation.load_upstream_direct(),
        verify=await shared_tls_context(),
    ) as client:
        yield client


async def runware_nb3_reopen(provider, task_uuid, headers, *, manual=False):
    """重启续查与手动取回：只按原 taskUUID 查询。返回形状与项目生图的取回入口一致。"""
    sensitive = (*headers.values(), strip_auth_scheme(headers.get('Authorization')))
    async with _nb3_client(provider, 'poll') as client:
        if manual:
            outcome, value, _ = await runware_nb3_query(client, task_uuid, headers, sensitive=sensitive)
            if outcome == 'failed':
                return outcome, {'error': _nb3_failed(value, task_uuid).detail, 'provider_confirmed_failure': True}
            return outcome, value if outcome == 'completed' else None
        raw = await runware_nb3_poll(client, task_uuid, headers, sensitive=sensitive)
    return extract_image(raw), raw


def _nb3_reference_data_url(ref):
    value = _generation_reference_value(ref)
    if value.startswith(('https://', 'http://')):
        # URL 引用仍由上游读取，不在本地抓取。
        return value
    raw, _, _ = generation_reference_bytes(ref, max_edge=2048)
    encoded = io.BytesIO()
    with Image.open(io.BytesIO(raw)) as image:
        if getattr(image, 'n_frames', 1) > 1:
            raise HTTPException(status_code=400, detail='Nano Banana 3 参考图请使用静态图片。')
        # #684：所有静态内联参考图都重编码发送副本，保留透明度和 EXIF 方向。
        alpha = 'A' in image.getbands() or 'transparency' in image.info
        metadata = {key: image.info[key] for key in ('icc_profile', 'exif') if image.info.get(key)}
        if image.mode == 'CMYK':
            metadata.pop('icc_profile', None)
        with image.convert('RGBA' if alpha else 'RGB') as work:
            work.save(encoded, 'WEBP', quality=90, **metadata)
    return f'data:image/webp;base64,{base64.b64encode(encoded.getvalue()).decode("ascii")}'


def _nb3_mask_data_url(ref, base_value):
    """#704：Google 要求蒙版是 PNG、与底图同尺寸、至少一个白色像素；白色表示要重绘的区域。"""
    if not base_value.startswith('data:image/'):
        # URL 底图由上游读取，本地无法确认尺寸，蒙版对不齐也会被计费。
        raise HTTPException(status_code=400, detail='Nano Banana 3 蒙版重绘的底图须为项目内图片。')
    with Image.open(io.BytesIO(base64.b64decode(base_value.split(';base64,', 1)[1]))) as base:
        size = base.size
    limits = _nb3_spec()['limits']
    if not limits['min_pixels'] <= size[0] * size[1] <= limits['max_pixels']:
        raise HTTPException(status_code=400, detail=(
            f'Nano Banana 3 蒙版重绘的底图像素数须在 {limits["min_pixels"]}–{limits["max_pixels"]} 之间'
            f'（当前 {size[0]}×{size[1]}）。'))
    try:
        raw, mime, _ = generation_reference_bytes(ref)
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=400, detail='Nano Banana 3 的蒙版必须是 PNG 图片。') from exc
    if mime != 'image/png':
        raise HTTPException(status_code=400, detail='Nano Banana 3 的蒙版必须是 PNG 图片。')
    with Image.open(io.BytesIO(raw)) as image:
        rgba = image.convert('RGBA')
    # 透明处按黑色处理；尺寸不同时用最近邻，避免插值出灰边。
    mask = Image.alpha_composite(Image.new('RGBA', rgba.size, (0, 0, 0, 255)), rgba).convert('L')
    if mask.size != size:
        mask = mask.resize(size, Image.Resampling.NEAREST)
    mask = mask.point(lambda value: 255 if value >= 128 else 0)
    if mask.getextrema()[1] != 255:
        raise HTTPException(status_code=400, detail='Nano Banana 3 的蒙版至少要有一个白色像素（白色表示要重绘的区域）。')
    encoded = io.BytesIO()
    mask.save(encoded, 'PNG')
    return f'data:image/png;base64,{base64.b64encode(encoded.getvalue()).decode("ascii")}'


async def runware_nb3_generate(prompt, size, model, references, provider, parameters, progress):
    checkpoint = generation.IMAGE_POLL_RECEIPT.get()
    if checkpoint is None:
        # 无法按原 taskUUID 取回的入口，不允许发计费请求。
        raise HTTPException(status_code=400, detail='Nano Banana 3 生图需要使用支持回执恢复的项目生图入口。')
    if not 3 <= len(str(prompt or '')) <= 45000:
        raise HTTPException(status_code=400, detail='Nano Banana 3 的提示词长度须为 3–45000 个字符。')
    images, masks = generation._split_image_reference_roles(references)
    if masks and (len(images), len(masks)) != (1, 1):
        raise HTTPException(status_code=400, detail='Nano Banana 3 蒙版重绘需要正好一张底图和一张蒙版。')
    generation._require_image_reference_limit(images, _nb3_spec()['limits']['max_reference_images'])
    wire = runware_nb3_wire_fields(size, parameters or {})
    width, height = parse_size_pair(wire['size'])
    task_uuid = str(uuid.uuid4())
    # #703：只有明确选了透明才发 settings，其余请求与 #680 逐字节一致；其他 settings（联网搜索等）仍不发。
    task = {'taskType': 'imageInference', 'taskUUID': task_uuid, 'model': AIR, 'positivePrompt': prompt,
            'width': width, 'height': height, 'outputFormat': _OUTPUT_FORMATS[wire['output_format']],
            'includeCost': True, 'deliveryMethod': 'async'}
    if wire.get('background') == 'transparent':
        task['settings'] = {'background': 'transparent'}
    values = []
    for index, ref in enumerate(images):
        value = await asyncio.to_thread(_nb3_reference_data_url, ref)
        if not value.startswith(('https://', 'data:image/')):
            generation._raise_unavailable_image_reference(index + 1)
        values.append(value)
    if values:
        task['inputs'] = {'referenceImages': values}
    if masks:
        task['inputs']['maskImage'] = await asyncio.to_thread(_nb3_mask_data_url, masks[0], values[0])
    headers = generation._svc._main('api_headers')(provider=provider, model=model)
    sensitive = (prompt, *headers.values(), strip_auth_scheme(headers.get('Authorization')), *values,
                 *([task['inputs']['maskImage']] if masks else []))
    async with _nb3_client(provider, 'generate') as client:
        # #493：复用 Soon 的保守本地预算，按实际发送的 JSON 字节数计量；Runware 不重提。
        request = client.build_request('POST', f'{ORIGIN}/runware/v1', json=[task],
                                       headers={**headers, **_CHANNEL, 'x-studio-request-model': 'runware/*'})
        if len(request.content) > SOON_BODY_LOCAL_BYTES:
            raise MultipartSizeFailure('参考图使请求体超过本地大小上限。请求未发出，不会扣费；'
                                       '请减少参考图数量，或换用更小的参考图。')
        # 落盘失败时直接抛出，不发 POST。
        retract = await checkpoint(task_uuid, provider, model, headers=headers, soon_runware=True)
        submit_observer = RUNWARE_SUBMIT_OBSERVER.get()
        try:
            with openai_image_submit_boundary(prompt, provider):
                response = await client.send(request, follow_redirects=False)
        except asyncio.CancelledError as exc:
            _nb3_log_submit(task_uuid, exc, sensitive)
            # 回执不等于提交，但取消正在发送的请求无法证明未扣费。
            if submit_observer is not None:
                submit_observer(task_uuid, True)
            raise
        except ImageSubmitNotSent as exc:
            _nb3_log_submit(task_uuid, exc, sensitive)
            await retract()
            raise
        except httpx.HTTPError as exc:
            _nb3_log_submit(task_uuid, exc, sensitive)
            # 超时或断连：上游可能已经受理。
            response = None
        else:
            _nb3_log_submit(task_uuid, response, sensitive)
        rejection = _nb3_submit_rejection(response, sensitive) if response is not None else None
        if rejection:
            await retract()
            raise rejection
        if submit_observer is not None:
            submit_observer(task_uuid, True)
        mark_accepted()
        try:
            outcome, value = 'running', None
            if response is not None and response.status_code < 300:
                outcome, value = _nb3_classify(_nb3_json(response), task_uuid, sensitive=sensitive, submitted=True)
            if outcome == 'failed':
                raise _nb3_failed(value, task_uuid)
            if outcome != 'completed':
                value = await runware_nb3_poll(client, task_uuid, headers, sensitive=sensitive,
                                               progress_callback=progress)
            return extract_image(value), value
        except Exception as exc:
            exc.upstream_task_id = task_uuid
            raise
