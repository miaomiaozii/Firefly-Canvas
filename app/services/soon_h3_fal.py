"""Soon H3 queue contracts, separate from legacy Fal and native MiniMax."""
from __future__ import annotations

import hashlib
import json
import re
from fractions import Fraction
from math import ceil

import httpx
from fastapi import HTTPException

from app.core import clamp_size_to_spec, effective_image_request_mode, effective_protocol, extract_images, parse_size_pair

from .generation_failures import (
    SoonH3SubmitRejected, UpstreamImageFailure, has_image_acceptance_evidence, redact_failure_detail,
)

ORIGIN = 'https://api.soonstudio.ai'
WIRE_MODEL = 'MiniMax-h3-image'
MEDIA_MODEL = 'MiniMax-h3-image:media'
CHANNEL_PREFIXES = {'fal': 'fal', 'media': ''}
QUEUES = {'fal': '/fal/minimax/h3-image', 'media': '/minimax/h3-image'}
ENDPOINTS = {'minimax/h3-image/text-to-image', 'minimax/h3-image/edit'}
LIMITS = {'min_edge': 468, 'max_edge': 7745, 'min_pixels': 655360, 'max_pixels': 20000000,
          'max_ratio': 3, 'size_multiple': 1}
REFERENCE_LIMIT = 16
CHANNEL_MISMATCH = '取回地址与原 H3 渠道不符，已在本地拒绝；本次不会额外扣费或重发。原提交的扣费状态未知。'


def task_label(channel):
    return f'Soon H3 {channel} 渠道'


def model_channel(model):
    key = (model or '').strip().casefold() if isinstance(model, str) else ''
    return {WIRE_MODEL.casefold(): 'fal', MEDIA_MODEL.casefold(): 'media'}.get(key)


def matches(provider, model):
    if not model_channel(model):
        return False
    try:
        url = httpx.URL(str(provider.get('base_url') or '').strip().rstrip('/'))
    except httpx.InvalidURL:
        return False
    return (url.scheme == 'https' and url.host == 'api.soonstudio.ai' and url.port is None
            and url.raw_path in (b'/', b'/v1') and not (url.userinfo or url.fragment)
            and not any(str(provider.get(key) or '').strip() for key in ('image_generation_endpoint', 'image_edit_endpoint'))
            and effective_protocol(provider, model) == 'openai'
            and effective_image_request_mode(provider, model) == 'openai')


def image_size(size, parameters):
    def invalid():
        return HTTPException(status_code=400, detail='Soon H3 输出要求每边 468–7745 像素、总面积 655360–20000000 像素、宽高比 1:3–3:1。')

    width, height = parameters.get('width'), parameters.get('height')
    size = str(size or '').strip()
    ratio = str(parameters.get('aspect_ratio') or '').strip().lower()
    parts = re.fullmatch(r'([0-9]{1,9})\s*:\s*([0-9]{1,9})', ratio)
    target = Fraction(1)
    if ratio not in ('', 'auto'):
        if not parts or not all(map(int, parts.groups())):
            raise invalid()
        target = Fraction(*map(int, parts.groups()))
        if not Fraction(1, 3) <= target <= 3:
            raise invalid()
    if size and size.lower() != 'auto':
        pair = parse_size_pair(size)
        if not all(pair) or any(value is not None and value != parsed
                                for value, parsed in zip((width, height), pair)):
            raise invalid()
        width, height = pair
    if width is None and height is None:
        edge = {'1k': 1024, '2k': 2048, '4k': 4096}.get(str(parameters.get('resolution') or '').lower(), 1024)
        width, height = ((edge, ceil(edge / target)) if target >= 1 else (ceil(edge * target), edge))
    if (not isinstance(width, int) or not isinstance(height, int) or min(width, height) <= 0
            or max(width, height) > 3 * min(width, height)):
        raise invalid()
    # Keep exact valid dimensions; the output bounds, not a 16-pixel grid, govern Fal snapping.
    if not (468 <= min(width, height) and max(width, height) <= 7745 and 655360 <= width * height <= 20000000):
        width, height = parse_size_pair(clamp_size_to_spec(f'{width}x{height}', LIMITS))
    if not (468 <= min(width, height) and max(width, height) <= 7745
            and 655360 <= width * height <= 20000000 and max(width, height) <= 3 * min(width, height)):
        raise invalid()
    return {'width': width, 'height': height}


def channel_headers(headers, channel):
    if channel == 'media':
        return {**headers, 'x-studio-channel-group': 'media', 'x-studio-request-model': WIRE_MODEL}
    return headers


def sensitive_receipt_headers(headers):
    # Channel/model header values are public labels, not credentials to redact from error text.
    return tuple(value for key, value in headers.items()
                 if key.lower() not in {'x-studio-channel-group', 'x-studio-request-model'})


def request_url(value, request_id, action, *, channel='fal', endpoint=None):
    queue = QUEUES.get(channel) if isinstance(channel, str) else None
    if not queue or not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', request_id):
        return ''
    try:
        url = httpx.URL(value)
    except httpx.InvalidURL:
        return ''
    if url.host != 'api.soonstudio.ai' or url.userinfo or url.fragment:
        return ''
    if url.scheme == 'http' and url.port in (None, 443):
        url = url.copy_with(scheme='https', port=None)
    if url.scheme != 'https' or url.port is not None:
        return ''
    suffix = '/' + action if action in ('status', 'cancel') else ''
    # Only the original task's queue resource can receive credentials or a cancellation.
    path = url.raw_path.partition(b'?')[0]
    if endpoint is not None and endpoint not in ENDPOINTS:
        return ''
    branches = ('', '/' + endpoint.rsplit('/', 1)[-1]) if endpoint else ('', '/text-to-image', '/edit')
    if not any(path == f'{queue}{branch}/requests/{request_id}{suffix}'.encode() for branch in branches):
        return ''
    return str(url)


def wire_fields(size, parameters):
    output_format = str(parameters.get('output_format') or 'png').lower()
    if output_format == 'jpg':
        output_format = 'jpeg'
    if output_format not in {'png', 'jpeg', 'webp'}:
        raise HTTPException(status_code=400, detail='Soon H3 仅支持 PNG、JPEG、WebP 输出。')
    return {'image_size': image_size(size, parameters), 'output_format': output_format}


def receipt_digest(fal):
    return hashlib.sha256(json.dumps(fal, sort_keys=True).encode()).hexdigest()


def _h3_returned_urls(submitted):
    return (
        ('status', submitted.get('status_url')),
        ('result', submitted.get('response_url') or submitted.get('result_url')),
        ('cancel', submitted.get('cancel_url')),
    )


def receipt_urls(submitted, request_id, *, channel, endpoint):
    return {action: request_url(value, request_id, action, channel=channel, endpoint=endpoint)
            for action, value in _h3_returned_urls(submitted)}


def has_cross_channel_receipt(submitted, request_id, *, channel):
    other = 'media' if channel == 'fal' else 'fal'
    return any(request_url(value, request_id, action, channel=other)
               for action, value in _h3_returned_urls(submitted))


def receipt_matches(fal, request_id, channel, model):
    endpoint = fal['endpoint']
    return (isinstance(channel, str) and channel == model_channel(model)
            and endpoint in ENDPOINTS and fal['prefix'] == CHANNEL_PREFIXES[channel]
            and all(isinstance(fal.get(action, ''), str) and (not fal.get(action) or
                    request_url(fal[action], request_id, action, channel=channel, endpoint=endpoint) == fal[action])
                    for action in ('status', 'result', 'cancel')))


def result_payload(payload, request_id):
    images = payload.get('images') if isinstance(payload, dict) else None
    # Ignore URLs elsewhere in the payload, such as echoed reference inputs or diagnostic links.
    outputs = {'images': images, 'request_id': request_id}
    if not isinstance(images, list) or not extract_images(outputs):
        return None
    from app.soon_h3_usage import parse_usage
    return {**outputs, 'h3_result_usage': parse_usage(payload)}


def _h3_fal_detail_messages(detail, sensitive):
    # Fal validation items can echo the submitted input; keep only known field names and redacted messages.
    fields = {'image_size', 'width', 'height', 'prompt', 'image_urls', 'output_format', 'sync_mode', 'num_images'}
    messages = []
    for item in detail[:4] if isinstance(detail, list) else [detail]:
        msg = item.get('msg') if isinstance(item, dict) else item
        if not isinstance(msg, str) or not msg.strip():
            continue
        loc = item.get('loc') if isinstance(item, dict) else None
        name = '.'.join(part for part in loc if isinstance(part, str) and part in fields) if isinstance(loc, list) else ''
        messages.append((f'{name}: ' if name else '') + redact_failure_detail(msg, sensitive=sensitive))
    return messages


def h3_submit_rejection(response, *, channel, sensitive=()):
    """Only before acceptance, a definitive HTTP rejection can rule out a dispatch."""
    status = response.status_code
    if not 400 <= status < 500 or status in (408, 425, 429):
        return None
    try:
        body = response.json()
    except ValueError:
        body = None
    if has_image_acceptance_evidence(body):
        return None
    messages = []
    gateway = []
    codes = ()
    if isinstance(body, dict):
        messages = _h3_fal_detail_messages(body.get('detail'), sensitive)
        error = body.get('error')
        fields = [body.get('message'), error]
        codes = (body.get('code'), error)
        if isinstance(error, dict):
            codes = (body.get('code'), error.get('code'), error.get('type'))
            fields.extend((error.get('message'), *codes[1:]))
        gateway = [redact_failure_detail(value.strip(), sensitive=sensitive)
                   for value in fields if isinstance(value, str) and value.strip()]
    reason = '；'.join(messages or gateway[:1]) or '服务商拒绝了提交。'
    # Match known gateway codes before redaction, which can hide a long code like insufficient_balance.
    balance_codes = {'insufficient_balance', 'insufficient_funds', 'insufficient_credits', 'insufficient_quota',
                     'quota_exhausted', 'quota_exceeded', 'payment_required', 'no_funds'}
    balance = any(isinstance(code, str) and code.strip().lower() in balance_codes for code in codes)
    balance |= any(re.search(r'\b(?:quota|(?:insufficient|not enough)[ _-]+(?:balance|funds|credits)|'
                             r'balance[ _-]+(?:insufficient|exhausted)|saldo)\b|余额不足|额度用尽|配额不足',
                             message, re.I) for message in (*messages, *gateway))
    return SoonH3SubmitRejected(
        f'{task_label(channel)}任务提交失败（HTTP {status}）：{reason}', status=status,
        balance_rejection=balance, sensitive=sensitive,
    )


def h3_rejection(response, *, channel, sensitive=(), stage, confirmed=False):
    """Render structured messages only; Fal validation details can echo input and signed URLs."""
    # Auth, lookup, and admission errors do not prove that an accepted job failed.
    if confirmed and response.status_code not in (400, 413, 415, 422):
        return None
    if not 400 <= response.status_code < 500 or response.status_code in (408, 425, 429):
        return None
    try:
        body = response.json()
    except ValueError:
        return None
    if not isinstance(body, dict) or (not confirmed and has_image_acceptance_evidence(body)):
        return None
    messages = _h3_fal_detail_messages(body.get('detail'), sensitive)
    if not messages:
        return None
    error = UpstreamImageFailure(
        f'{task_label(channel)}{stage}失败（HTTP {response.status_code}）：' + '；'.join(messages),
        status=response.status_code, code='invalid_params', sensitive=sensitive,
    )
    error.provider_confirmed_failure = confirmed
    error.submission_unknown = False
    return error
