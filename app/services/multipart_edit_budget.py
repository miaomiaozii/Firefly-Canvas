"""Sending-copy budget for the OpenAI-compatible multipart edit adapter (#589)."""

import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from fastapi import HTTPException
from PIL import Image

from .agent_ops_async import run_blocking_to_completion
from .generation_failures import MultipartSizeFailure, has_image_acceptance_evidence, redact_failure_detail
from .image_request_budget import PreparedReference, reference_pixel_dimensions, reference_projection, temporary_413_target


_BATCH = ContextVar('multipart_edit_budget', default=None)
_SIZE_CODES = {'payload_too_large', 'LIMIT_FILE_SIZE', 'request_entity_too_large'}


@contextmanager
def multipart_edit_budget_scope():
    token = _BATCH.set({})
    try:
        yield
    finally:
        _BATCH.reset(token)


def multipart_edit_budget(key, load_files, limit, sensitive, has_output):
    jobs = _BATCH.get()
    if jobs is not None and key in jobs:
        return jobs[key]
    job = _MultipartEditBudget(load_files, limit, sensitive, has_output)
    if jobs is not None:
        jobs[key] = job
    return job


class MultipartReference:
    def __init__(self, index, path, mime, *, optimized=None, max_pixels=None):
        self.index = index
        self.path = path
        self.max_pixels = max_pixels
        self.upload = optimized or (path.name, path, mime)
        self.size = len(optimized[1]) if optimized else path.stat().st_size
        self.prepared = None
        self.exhausted = False
        self.row = {'index': index, 'byte_count': self.size, 'changed': False, 'stage': -1}
        try:
            with Image.open(path) as image:
                self.exhausted = getattr(image, 'n_frames', 1) > 1
                fmt = image.format
                requires_resize = reference_pixel_dimensions(*image.size, max_pixels) != image.size
                self.row.update(source_format=fmt, final_format='WEBP' if optimized else fmt,
                                from_width=image.width, from_height=image.height,
                                width=image.width, height=image.height, quality=None, lossless=bool(optimized))
        except (OSError, ValueError, Image.DecompressionBombError) as exc:
            if max_pixels is not None:
                raise HTTPException(status_code=400, detail={
                    'code': 'image_generation_reference_invalid',
                    'message': '无法检查参考图的像素尺寸，请检查原图。',
                }) from exc
            # An opaque legacy upload can still be sent as-is, but cannot enter the ladder.
            self.exhausted = True
            return
        if requires_resize:
            if not self._prepare():
                raise HTTPException(status_code=400, detail={
                    'code': 'image_generation_reference_invalid',
                    'message': '超出尺寸上限的参考图无法缩小，请检查原图。',
                })
            self._take_stage()
        elif max_pixels is None and not self.exhausted and not optimized and fmt not in {'PNG', 'JPEG'} and self._prepare():
            self._take_stage()

    def _prepare(self):
        try:
            self.prepared = PreparedReference(self.index, raw=self.path.read_bytes(), max_pixels=self.max_pixels)
        except (OSError, ValueError, Image.DecompressionBombError):
            self.exhausted = True
            return False
        return True

    def _take_stage(self):
        ref = self.prepared
        suffix = '.png' if ref.current_mime == 'image/png' else '.jpg'
        self.upload = (self.path.stem + suffix, ref.current_raw(), ref.current_mime)
        self.size = ref.current_bytes
        self.row = reference_projection(ref)

    def shrink(self):
        if self.exhausted or (self.prepared is None and not self._prepare()):
            return False
        ref = self.prepared
        # A JPEG stage can be larger than an already optimized original. Never resend a larger copy.
        while True:
            if ref.changed and ref.current_bytes < self.size:
                self._take_stage()
                return True
            if not ref.has_next_stage():
                self.exhausted = True
                return False
            ref.advance()


def _size_rejection(response, sensitive, has_output):
    try:
        body = response.json()
    except ValueError:
        body = None
    error = body.get('error', body) if isinstance(body, dict) else None
    tokens = (error.get('type'), error.get('code')) if isinstance(error, dict) else ()
    signal = next((value for value in tokens if isinstance(value, str) and value in _SIZE_CODES), '')
    if response.status_code != 413 and not signal:
        admitted = 200 <= response.status_code < 300 and not (isinstance(body, dict) and body.get('error'))
        return '', False, admitted
    if has_image_acceptance_evidence(body) or has_output(body):
        return '', True, False
    reason = error.get('message') if isinstance(error, dict) else error
    if not isinstance(reason, str) or not reason.strip():
        reason = signal or (response.text if body is None else '') or 'HTTP 413'
    return redact_failure_detail(reason.strip(), sensitive=sensitive) or 'HTTP 413', False, False


class _MultipartEditBudget:
    def __init__(self, load_files, limit, sensitive, has_output):
        self.load_files = load_files
        self.limit = limit
        self.sensitive = sensitive
        self.has_output = has_output
        self.lock = asyncio.Lock()
        self.refs = None
        self.mask = None
        self.ready = False
        self.version = 0
        self.rejected = []
        self.resubmits = 0
        self.terminal = ''

    def _prepare_files(self):
        refs, mask = self.load_files()
        if self.limit is not None:
            for ref in refs:
                if ref.size > self.limit.hard_bytes:
                    while ref.size > self.limit.local_bytes and ref.shrink():
                        pass
                    if ref.size > self.limit.hard_bytes:
                        self.terminal = '参考图超过服务商的单文件上限，未提交（未扣费）。请换小一点的参考图。'
                        break
            if mask and mask[1].stat().st_size > self.limit.hard_bytes:
                self.terminal = '蒙版超过服务商的单文件上限，未提交（未扣费）。请换小一点的蒙版。'
        self.refs, self.mask = refs, mask

    def _shrink_for_body(self, rejected_bytes):
        # Each rejection advances just the largest reference with a smaller stage available.
        for ref in sorted(self.refs, key=lambda ref: (-ref.size, ref.index)):
            target = ref.size - (rejected_bytes - temporary_413_target(rejected_bytes))
            if ref.shrink():
                while ref.size > target and ref.shrink():
                    pass
                return True
        return False

    def _snapshot(self):
        return ([('image', ref.upload) for ref in self.refs] + ([('mask', self.mask)] if self.mask else []),
                [ref.row for ref in self.refs], self.version)

    def _report(self, record, rows, body_bytes):
        changed = any(row['changed'] for row in rows)
        if changed or self.rejected:
            record({'transport': 'multipart',
                    'policy': 'unknown_cap_413' if self.rejected else ('known_cap' if self.limit else 'multipart'),
                    'changed': changed, 'body_bytes': body_bytes, 'resubmits': self.resubmits,
                    'rejected_body_bytes': list(self.rejected), 'references': rows})

    async def _next_snapshot(self, reason, body_bytes, version, rows, record):
        self.rejected.append(body_bytes)
        self._report(record, rows, body_bytes)
        if not self.terminal and self.resubmits < 4:
            # A late rejection of an old copy can reuse the newer one without recompressing it.
            if version != self.version or await run_blocking_to_completion(self._shrink_for_body, body_bytes):
                if version == self.version:
                    self.version += 1
                self.resubmits += 1
                return self._snapshot()
        if not self.terminal:
            self.terminal = f'参考图太大，服务商拒收（未扣费）：{reason}。请换小一点的参考图。'
        raise MultipartSizeFailure(self.terminal)

    async def _send_until_admitted(self, post, record, snapshot):
        while True:
            files, rows, version = snapshot
            response, body_bytes = await post(files)
            reason, contradictory, admitted = _size_rejection(response, self.sensitive, self.has_output)
            if not reason:
                self._report(record, rows, body_bytes)
                self.ready |= admitted
                return response, contradictory
            snapshot = await self._next_snapshot(reason, body_bytes, version, rows, record)

    async def send(self, post, record):
        # One leader learns the size limit before siblings send. After admission, normal slots may run concurrently.
        if not self.ready:
            async with self.lock:
                if not self.ready:
                    if self.refs is None:
                        await run_blocking_to_completion(self._prepare_files)
                    if self.terminal:
                        self._report(record, [ref.row for ref in self.refs], 0)
                        raise MultipartSizeFailure(self.terminal)
                    return await self._send_until_admitted(post, record, self._snapshot())
        async with self.lock:
            if self.terminal:
                self._report(record, [ref.row for ref in self.refs], self.rejected[-1])
                raise MultipartSizeFailure(self.terminal)
            snapshot = self._snapshot()
        files, rows, version = snapshot
        response, body_bytes = await post(files)
        reason, contradictory, _ = _size_rejection(response, self.sensitive, self.has_output)
        if not reason:
            self._report(record, rows, body_bytes)
            return response, contradictory
        async with self.lock:
            snapshot = await self._next_snapshot(reason, body_bytes, version, rows, record)
            return await self._send_until_admitted(post, record, snapshot)
