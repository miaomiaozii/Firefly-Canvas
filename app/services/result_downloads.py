"""Private, restartable retrieval of already-generated image results (#493)."""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import math
import re
import shutil
from asyncio import sleep as retry_delay
from contextlib import AsyncExitStack, asynccontextmanager
from contextvars import ContextVar
from weakref import WeakValueDictionary
import threading
import time
import urllib.parse
import uuid
from urllib.request import parse_http_list
from datetime import datetime, timezone
from pathlib import Path

import httpx

from firefly_json_io import write_json_atomic
from firefly_projects import InvalidMutation, ProjectHistoryUnavailable, ProjectNotFound, ProjectStoreError
from app.media_types import TRACKED_IMAGE_OUTPUT_FORMATS, validated_image_format_metadata
from app.services import download_route, receive_estimates
from app.services.project_history_settlement import settle_with_readable_history

MAX_BYTES = 1024 * 1024 * 1024
BACKOFF = (1, 3, 10)
EXPIRED = '结果链接已过期，无法取回'
_PRIVATE_DOWNLOAD = ContextVar('private_result_download', default=False)


class _PrivateDownloadLogFilter(logging.Filter):
    def filter(self, record):
        return not _PRIVATE_DOWNLOAD.get()


for _private_logger in ('httpx', 'httpcore.connection', 'httpcore.http11', 'httpcore.http2', 'httpcore.proxy'):
    logging.getLogger(_private_logger).addFilter(_PrivateDownloadLogFilter())


class ResultLinkExpired(ProjectStoreError):
    pass


class ResultRecoveryPending(ProjectStoreError):
    pass


def provider_identity(provider, headers=None, *, model=None):
    # Only a digest is persisted; changed credentials/account/group must not query another account's task.
    identity = {k: provider.get(k) for k in
        ('id', 'base_url', 'image_base_url', 'protocol', 'type', 'group', 'channel', 'image_request_mode')}
    if model is not None:
        from app.core import effective_image_request_mode, effective_protocol
        identity.update(model=model, image_request_mode=effective_image_request_mode(provider, model),
                        protocol=effective_protocol(provider, model))
    identity['headers'] = dict(headers or {})
    return hashlib.sha256(json.dumps(identity, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def result_metadata(candidate, raw, received_at):
    value = candidate.get('value')
    metadata = dict(candidate)
    def visit(obj, depth=0):
        if depth > 10:
            return
        if isinstance(obj, dict):
            if value and value in (obj.get('url'), obj.get('value'), obj.get('image_url')):
                metadata.update(obj)
            for item in obj.values():
                if isinstance(item, (dict, list)):
                    visit(item, depth + 1)
        elif isinstance(obj, list):
            for item in obj:
                visit(item, depth + 1)
    visit(raw)
    if isinstance(raw, dict):
        for key in ('expires_at', 'expiresAt', 'expires_in'):
            if key in raw:
                metadata.setdefault(key, raw[key])
    expiry = metadata.get('expires_at', metadata.get('expiresAt'))
    if expiry is None and isinstance(raw, dict):
        expiry = raw.get('expires_at', raw.get('expiresAt'))
    if expiry is not None:
        try:
            expiry = float(expiry)
            if expiry > 1e12:
                expiry /= 1000
        except (ValueError, TypeError):
            try:
                stamp = datetime.fromisoformat(str(expiry).replace('Z', '+00:00'))
                expiry = (stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)).timestamp()
            except ValueError:
                expiry = None
    if expiry is None and metadata.get('expires_in') is not None:
        try:
            expiry = received_at + float(metadata['expires_in'])
        except (TypeError, ValueError):
            expiry = None
    if expiry is not None and not math.isfinite(expiry):
        expiry = None
    expected = metadata.get('expected_bytes', metadata.get('content_length', metadata.get('size_bytes')))
    expected = int(expected) if str(expected or '').isdigit() else None
    return {'url': value, 'received_at': received_at, 'expires_at': expiry if expiry is not None else received_at + 86400,
            **({'https_only': True} if candidate.get('https_only') is True else {}),
            'expiry_estimated': expiry is None,
            'expected_bytes': expected, 'etag': '', 'sha256': str(metadata.get('sha256') or '').lower()}


class _AsyncLimit:
    # Project generation runs on several event loops; host admission cannot be loop-local.
    def __init__(self, count):
        self.slots = threading.BoundedSemaphore(count)

    async def __aenter__(self):
        while not self.slots.acquire(blocking=False):
            await asyncio.sleep(0.015)

    async def __aexit__(self, *_args):
        self.slots.release()


_HOST_LIMITS = WeakValueDictionary()
_HOST_GUARD = threading.Lock()
# #692: im.runware.ai measured 50 KB/s on one direct connection; 8 ranges through the system proxy
# reached 1295 KB/s and 16 direct ranges hit the line's total bandwidth.
SEGMENT_COUNT = 8
SEGMENT_MIN_BYTES = 4 * 1024 * 1024
SEGMENT_RETRIES = 3
_SEGMENT_RETRY_DELAY = 0.5
_MAX_SEGMENTS = 16
# All segments of one result must run at once; the cap still bounds concurrent results on a host.
_HOST_CONNECTIONS = SEGMENT_COUNT
_STALL_BYTES = 32 * 1024
STALL_SECONDS = 15.0
_READ_TIMEOUT = 90.0
_REDIRECTS = {301, 302, 303, 307, 308}


class _InvalidSegment(ProjectStoreError):
    pass


class _StalledRead(Exception):
    pass


class _SegmentDropped(Exception):
    pass


def _strong_etag(value):
    return isinstance(value, str) and bool(re.fullmatch(r'"[\x21\x23-\x7e\x80-\xff]*"', value))


def _range_validator(etag, last_modified):
    """If-Range value for segments, or '' when the representation cannot be pinned.

    Last-Modified counts only when the origin sends no ETag at all. im.runware.ai sends no ETag and a
    Last-Modified about a week after its Date header, so RFC 9110's strong-date rule would never let
    it segment (#692). Each segment must still echo that exact Last-Modified and Content-Range, and the
    joined file must decode before it is used.
    """
    if etag:
        return etag if _strong_etag(etag) else ''
    return last_modified or ''


def _segment_plan(state):
    manifest = state.get('segments')
    if manifest == 'v1':
        # Receipts written before #692 used four parts.
        return 4
    count = state.get('segment_count')
    return count if manifest == 'v2' and type(count) is int and 2 <= count <= _MAX_SEGMENTS else None


@asynccontextmanager
async def _stream_original(client, url, resolve, range_headers, before_request):
    current = url
    for redirects in range(6):
        target, headers, extensions = await resolve(current)
        host = urllib.parse.urlsplit(current).hostname or ''
        with _HOST_GUARD:
            limit = _HOST_LIMITS.get(host)
            if limit is None:
                limit = _HOST_LIMITS[host] = _AsyncLimit(_HOST_CONNECTIONS)
        async with limit, AsyncExitStack() as stack:
            if before_request is not None:
                before_request()
            download_route.request_started()
            request = client.stream('GET', target, headers={**headers, 'Accept-Encoding': 'identity', **range_headers},
                                    extensions=extensions)
            # Waiting for a host slot is not an on-wire stall. A verified range may reconnect even before headers.
            try:
                async with asyncio.timeout(STALL_SECONDS if range_headers else None):
                    response = await stack.enter_async_context(request)
            except TimeoutError:
                raise _StalledRead from None
            if response.status_code not in _REDIRECTS:
                if response.status_code in {403, 404}:
                    raise ResultLinkExpired(EXPIRED)
                yield response, current
                return
            location = response.headers.get('location')
            if not location or redirects == 5:
                raise ProjectStoreError('结果链接重定向过多')
            current = urllib.parse.urljoin(current, location)


def _content_length(response):
    value = response.headers.get('content-length')
    if value is not None and not re.fullmatch(r'[0-9]+', value):
        raise ProjectStoreError('结果长度声明无效')
    return int(value) if value is not None else None


def _segment_layout(total, count):
    return [(i * total // count, (i + 1) * total // count - 1) for i in range(count)]


def _segment_path(path, index):
    part = path.with_name(f'{path.name}.segment-{index}')
    if part.is_symlink():
        raise ProjectStoreError('结果分段文件无效')
    return part


def _clear_segments(path, state):
    for index in range(_MAX_SEGMENTS):
        _segment_path(path, index).unlink(missing_ok=True)
    for key in ('segments', 'segment_count', 'assembled'):
        state.pop(key, None)


class _ReadWindow:
    def __init__(self):
        self.last_progress = asyncio.get_running_loop().time()

    def reconnect(self):
        if asyncio.get_running_loop().time() - self.last_progress >= _READ_TIMEOUT:
            raise httpx.ReadTimeout('结果连接未在读取期限内恢复')

    async def consume(self, response, path, offset, goal, progress, *, resumable):
        loop = asyncio.get_running_loop()
        chunks = response.aiter_bytes().__aiter__()
        added = window_bytes = 0
        window_end = loop.time() + STALL_SECONDS
        with path.open('ab' if offset else 'wb', buffering=0) as handle:
            while True:
                try:
                    if resumable:
                        async with asyncio.timeout_at(window_end):
                            chunk = await anext(chunks)
                    else:
                        chunk = await anext(chunks)
                except StopAsyncIteration:
                    break
                except TimeoutError:
                    raise _StalledRead from None
                added += len(chunk)
                window_bytes += len(chunk)
                download_route.received(len(chunk))
                if offset + added > goal:
                    raise ProjectStoreError('结果长度超过声明或 1GB 限制')
                handle.write(chunk)
                progress()
                if window_bytes >= _STALL_BYTES:
                    self.last_progress = loop.time()
                    window_end = self.last_progress + STALL_SECONDS
                    window_bytes = 0
        return added


def _clear_result_prefix(path, state, save):
    path.unlink(missing_ok=True)
    state.pop('immutable_url_sha256', None)
    state.pop('last_modified', None)
    state.update(etag='', encoding='identity', total_bytes=None, downloaded_bytes=0)
    save()


async def _read_segment(client, url, resolve, part, start, end, total, validators, progress, before_request):
    etag, last_modified = validators
    window = _ReadWindow()
    length = end - start + 1
    drops = 0
    while True:
        count = part.stat().st_size if part.exists() else 0
        if count == length:
            return None
        if count > length:
            raise _InvalidSegment('结果分段长度不匹配')
        low = start + count
        headers = {'Range': f'bytes={low}-{end}', 'If-Range': _range_validator(etag, last_modified)}
        try:
            async with _stream_original(client, url, resolve, headers, before_request) as (response, _):
                if response.status_code not in {200, 206, 412, 416}:
                    response.raise_for_status()
                try:
                    declared = _content_length(response)
                except ProjectStoreError as exc:
                    raise _InvalidSegment('结果分段长度声明无效') from exc
                if (response.status_code != 206 or response.headers.get('etag', '') != etag
                        or (not etag and response.headers.get('last-modified') != last_modified)
                        or response.headers.get('content-encoding', 'identity').lower() != 'identity'
                        or response.headers.get('content-range') != f'bytes {low}-{end}/{total}'
                        or (declared is not None and declared != end - low + 1)):
                    raise _InvalidSegment('结果分段校验失败')
                try:
                    added = await window.consume(response, part, count, length, progress, resumable=True)
                except ProjectStoreError as exc:
                    raise _InvalidSegment('结果分段长度不匹配') from exc
                if count + added != length:
                    raise _SegmentDropped
                return response
        except _StalledRead:
            progress()
            window.reconnect()
        except (httpx.TransportError, _SegmentDropped) as exc:
            # Only this range reconnects; the caller restarts as one whole GET once retries run out.
            drops += 1
            if drops > SEGMENT_RETRIES:
                raise _InvalidSegment('结果分段重试已用尽') from exc
            progress()
            await asyncio.sleep(_SEGMENT_RETRY_DELAY)


def _join_segments(path, parts, total):
    temporary = path.with_name(f'{path.name}.joining')
    try:
        if temporary.is_symlink():
            raise ProjectStoreError('结果分段文件无效')
        with temporary.open('wb') as target:
            for part in parts:
                with part.open('rb') as source:
                    shutil.copyfileobj(source, target, length=1024 * 1024)
        if temporary.stat().st_size != total:
            raise ProjectStoreError('结果下载不完整')
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _download_progress(state, size_on_disk, save, total):
    last_saved = time.monotonic()
    # Disk offsets resume the transfer. Keep progress snapshots bounded even
    # when segments wait for the shared host limit or an origin sends slowly.
    step = (total + 31) // 32 if total else 1

    def progress():
        nonlocal last_saved
        now = time.monotonic()
        if now - last_saved >= 0.5:
            downloaded = size_on_disk()
            if downloaded >= state.get('downloaded_bytes', 0) + step:
                last_saved = now
                state['downloaded_bytes'] = downloaded
                save()

    return progress


async def _assemble_checked(path, state, save):
    from app.core import validate_generated_image
    from app.services.agent_ops_async import run_blocking_to_completion
    # Equal lengths do not prove the ranges came from one image (#692).
    try:
        await run_blocking_to_completion(validate_generated_image, path)
    except ProjectStoreError as exc:
        raise _InvalidSegment('结果分段拼接后无法解码') from exc
    _clear_segments(path, state)
    state.update(downloaded_bytes=state['total_bytes'], assembled=True)
    save()


async def _read_segments(client, url, resolve, path, state, save, before_request, count):
    total, validators = state['total_bytes'], (state.get('etag', ''), state.get('last_modified', ''))
    parts = [_segment_path(path, i) for i in range(count)]
    on_disk = lambda: sum(p.stat().st_size for p in parts if p.exists())  # noqa: E731
    progress = _download_progress(state, on_disk, save, total)
    download_route.expect(total - on_disk())

    tasks = [asyncio.create_task(_read_segment(client, url, resolve, part, start, end, total, validators, progress,
                                               before_request))
             for part, (start, end) in zip(parts, _segment_layout(total, count))]
    try:
        responses = await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    # The completed parts remain restartable until the assembled file replaces its path atomically.
    from app.services.agent_ops_async import run_blocking_to_completion
    download_route.transfer_finished()
    await run_blocking_to_completion(_join_segments, path, parts, total)
    await _assemble_checked(path, state, save)
    return next((response for response in responses if response is not None), None)


async def stream_result(url, path, state, save, *, client_factory=None, resolve=None, before_request=None):
    """Resume only a validated representation; immutable responses can use a serial range without an ETag."""
    if resolve is None:
        from app.core import ensure_public_generation_target
        resolve = ensure_public_generation_target
    if state.get('https_only') is True:
        resolve = download_route.https_only(resolve)
    # The proxy route resumes the direct route's validated partial file or segments.
    return await download_route.direct_then_proxy(
        url, lambda: _stream_result(url, path, state, save, client_factory, resolve, before_request),
        lambda proxy: _stream_result(url, path, state, save, client_factory, download_route.proxied(resolve),
                                     before_request, proxy=proxy))


async def _stream_result(url, path, state, save, client_factory, resolve, before_request, **route):
    from app.services.image_transport import create_image_transport_client, shared_tls_context
    window = _ReadWindow()
    allow_segments = True
    ready = None
    verify = await shared_tls_context(trust_env=False)
    async with create_image_transport_client(client_factory=client_factory, phase_tag='download',
                              timeout=httpx.Timeout(connect=20, read=_READ_TIMEOUT, write=60, pool=20),
                              limits=httpx.Limits(max_keepalive_connections=0),
                              follow_redirects=False, trust_env=False, verify=verify, **route) as client:
        while True:
            offset = path.stat().st_size if path.exists() else 0
            etag = state.get('etag', '')
            total = state.get('total_bytes')
            if state.get('assembled') and offset and offset == total:
                break
            if state.get('segments'):
                try:
                    count = _segment_plan(state)
                    if (count is None or type(total) is not int or not SEGMENT_MIN_BYTES <= total <= MAX_BYTES
                            or not _range_validator(etag, state.get('last_modified', ''))
                            or state.get('expected_bytes') not in (None, total)):
                        raise _InvalidSegment('结果分段收据无效')
                    if offset == total:
                        # Interrupted after atomic assembly, before retiring the manifest.
                        await _assemble_checked(path, state, save)
                    else:
                        ready = await _read_segments(client, url, resolve, path, state, save, before_request, count)
                    break
                except _InvalidSegment:
                    _clear_segments(path, state)
                    _clear_result_prefix(path, state, save)
                    allow_segments = False
                    continue
            immutable_url = state.get('immutable_url_sha256')
            identity = state.get('encoding', 'identity') == 'identity'
            resume_etag = bool(offset and identity and _strong_etag(etag))
            resume_immutable = bool(identity and not etag and immutable_url and type(total) is int
                                    and 0 < offset < total <= MAX_BYTES)
            resumable = resume_etag or resume_immutable
            headers = {'Range': f'bytes={offset}-'} if resumable else {}
            if resume_etag:
                headers['If-Range'] = etag
            try:
                async with _stream_original(client, url, resolve, headers, before_request) as (response, final_url):
                    if response.status_code == 416 and resumable:
                        _clear_result_prefix(path, state, save)
                        raise ProjectStoreError('结果续传范围已失效')
                    response.raise_for_status()
                    encoding = response.headers.get('content-encoding', 'identity').lower()
                    declared = _content_length(response)
                    new_etag = response.headers.get('etag', '')
                    new_immutable_url = None
                    if response.status_code == 206:
                        match = re.fullmatch(r'bytes ([0-9]+)-([0-9]+)/([0-9]+)',
                                             response.headers.get('content-range', ''))
                        # A redirect may pick a different object. An immutable receipt covers only its final URL.
                        same_source = (resume_etag and new_etag == etag) or (
                            resume_immutable and not new_etag
                            and hashlib.sha256(final_url.encode()).hexdigest() == immutable_url)
                        if not same_source or not match or encoding != 'identity':
                            _clear_result_prefix(path, state, save)
                            raise ProjectStoreError('结果续传校验失败')
                        start, end, new_total = map(int, match.groups())
                        if (start != offset or end < start or end != new_total - 1
                                or (total is not None and new_total != total)
                                or (declared is not None and declared != end - start + 1)):
                            _clear_result_prefix(path, state, save)
                            raise ProjectStoreError('结果续传范围不匹配')
                        if resume_immutable:
                            new_immutable_url = immutable_url
                    elif response.status_code == 200:
                        # An ignored Range is a full replacement, never an append.
                        was_resuming = resumable
                        offset = 0
                        new_total = declared if encoding == 'identity' else None
                        accept_ranges = response.headers.get('accept-ranges', '').strip().lower() == 'bytes'
                        last_modified = '' if new_etag else response.headers.get('last-modified', '')
                        if (allow_segments and not was_resuming and accept_ranges
                                and _range_validator(new_etag, last_modified)
                                and new_total is not None and SEGMENT_MIN_BYTES <= new_total <= MAX_BYTES
                                and state.get('expected_bytes') in (None, new_total)):
                            _clear_segments(path, state)
                            path.unlink(missing_ok=True)
                            state.pop('immutable_url_sha256', None)
                            state.update(etag=new_etag, last_modified=last_modified, encoding='identity',
                                         total_bytes=new_total, downloaded_bytes=0, segments='v2',
                                         segment_count=SEGMENT_COUNT)
                            save()
                            continue
                        if (new_etag == '' and accept_ranges and new_total is not None and 0 < new_total <= MAX_BYTES
                                and any(directive.lower() == 'immutable' for directive in
                                        parse_http_list(response.headers.get('cache-control', '')))):
                            new_immutable_url = hashlib.sha256(final_url.encode()).hexdigest()
                    else:
                        raise ProjectStoreError('结果下载响应状态无效')
                    if ((new_total is not None and new_total > MAX_BYTES)
                            or (declared is not None and declared > MAX_BYTES)):
                        raise ProjectStoreError('在线模型返回的图片超过 1GB 限制')
                    if offset == 0:
                        # Commit the new representation only after truncating any old partial.
                        path.write_bytes(b'')
                    if new_immutable_url:
                        state['immutable_url_sha256'] = new_immutable_url
                    else:
                        state.pop('immutable_url_sha256', None)
                    state.pop('last_modified', None)
                    state.update(etag=new_etag, encoding=encoding, total_bytes=new_total, downloaded_bytes=offset)
                    save()
                    progress = _download_progress(state, lambda: path.stat().st_size, save, new_total)
                    if new_total is not None:
                        download_route.expect(new_total - offset)

                    try:
                        added = await window.consume(response, path, offset, new_total or MAX_BYTES, progress,
                            resumable=bool(new_immutable_url) or (_strong_etag(new_etag) and encoding == 'identity'))
                    finally:
                        state['downloaded_bytes'] = path.stat().st_size
                        save()
                    # num_bytes_downloaded is wire/compressed bytes; aiter_bytes yields decoded bytes.
                    if ((declared is not None and response.num_bytes_downloaded != declared)
                            or (new_total is not None and offset + added != new_total)):
                        raise ProjectStoreError('结果下载不完整')
                    ready = response
                    break
            except _StalledRead:
                window.reconnect()
    if state.get('expected_bytes') is not None and path.stat().st_size != state['expected_bytes']:
        path.unlink(missing_ok=True)
        raise ProjectStoreError('结果大小与预期不符')
    return ready


class _AsyncClaim:
    # Generation executors and HTTP handlers use different event loops.
    def __init__(self):
        self.lock = threading.Lock()

    async def __aenter__(self):
        while not self.lock.acquire(blocking=False):
            await asyncio.sleep(0.02)
        return self

    async def __aexit__(self, *_args):
        self.lock.release()


class ResultDownloads:
    def __init__(self, root, app):
        self.root = Path(root)
        self.app = app
        self.guard = app.FIREFLY_PROJECT_STORE.result_download_io
        self.locks = WeakValueDictionary()
        self.history_writes = WeakValueDictionary()
        self.history_limits = WeakValueDictionary()
        self.resume_locks = WeakValueDictionary()
        self.store = app.FIREFLY_PROJECT_STORE
        self.closing = False
        self.active = {}

    def _worker(self):
        from contextlib import contextmanager

        @contextmanager
        def claim():
            task = asyncio.current_task()
            with self.guard:
                if self.closing:
                    raise asyncio.CancelledError
                owner = task not in self.active
                if owner:
                    self.active[task] = threading.Event()
            try:
                yield
            finally:
                if owner:
                    with self.guard:
                        self.active.pop(task).set()
        return claim()

    async def shutdown(self):
        # HTTP retrieval and generation archives can belong to different event loops.
        with self.guard:
            self.closing = True
            active = list(self.active.items())
        for task, _ in active:
            if not task.done():
                task.get_loop().call_soon_threadsafe(task.cancel)
        local = [task for task, _ in active if task.get_loop() is asyncio.get_running_loop()]
        if local:
            await asyncio.gather(*local, return_exceptions=True)
        for task, settled in active:
            if task.get_loop() is not asyncio.get_running_loop():
                await asyncio.to_thread(settled.wait)

    def _paths(self, history_id='generation-*'):
        if history_id != 'generation-*' and not re.fullmatch(r'generation-[a-f0-9]{32}', history_id):
            raise InvalidMutation('生成记录标识无效')
        for path in self.root.glob('*/private-result-downloads/' + history_id + '.json'):
            safe = self.app.FIREFLY_PROJECT_STORE.image_result_download_queue_path(path.parent.parent.name, path.stem)
            if Path(safe) == path.resolve():
                yield path

    def load(self, history_id, project_id=None):
        with self.guard:
            path = (Path(self.app.FIREFLY_PROJECT_STORE.image_result_download_queue_path(project_id, history_id))
                    if project_id is not None else next(self._paths(history_id), None))
            if path is None or not path.exists():
                raise FileNotFoundError(history_id)
            if self.store.is_image_result_download_retired(path.parent.parent.name, history_id):
                raise FileNotFoundError(history_id)
            return json.loads(path.read_text(encoding='utf-8'))

    def save(self, queue):
        with self.guard:
            path = self.app.FIREFLY_PROJECT_STORE.image_result_download_queue_path(queue['project_id'], queue['history_id'])
            write_json_atomic(path, queue, keep_backup=False)

    def _live_queue(self, history_id, project_id, generation):
        latest = self.load(history_id, project_id)
        if generation is not None and latest['generation'] != generation:
            raise InvalidMutation('原生成记录已失效')
        return latest

    def _save_live(self, queue):
        with self.guard:
            latest = self._live_queue(queue['history_id'], queue['project_id'], queue['generation'])
            # Failure reports must not overwrite a sibling's in-flight checkpoint.
            items = {item['id']: item for item in latest['items']}
            items.update({item['id']: item for item in queue['items'] if item['id'] not in items})
            queue['items'] = sorted(items.values(), key=lambda item: item.get('index', 0))
            self.save(queue)

    def _save_item(self, queue, item):
        # Each downloader owns one item; merging under the guard avoids replaying its stale siblings.
        with self.guard:
            latest = self._live_queue(queue['history_id'], queue['project_id'], queue['generation'])
            for index, current in enumerate(latest['items']):
                if current['id'] == item['id']:
                    if not current.get('output') or item.get('output'):
                        latest['items'][index] = copy.deepcopy(item)
                        self.save(latest)
                    return
        raise InvalidMutation('原结果槽身份已失效')

    def _claim(self, claims, key, new):
        with self.guard:
            value = claims.get(key)
            if value is None:
                value = claims[key] = new()
            return value

    def find_task(self, project_id, task_id):
        if not self.root.exists():
            return None
        for path in self._paths():
            try:
                queue = self.load(path.stem, path.parent.parent.name)
            except FileNotFoundError:
                # Completion can remove the sidecar after enumeration; do not hide corrupt queues.
                continue
            if queue['project_id'] == project_id and queue['task_id'] == task_id:
                return queue
        return None

    def _projects_identity(self):
        return self.store.image_result_download_projects_identity()

    def validate(self, queue, project_id, *, agent_recovery=False):
        if queue['project_id'] != project_id or queue.get('projects_identity') != self._projects_identity():
            raise InvalidMutation('原项目库或生成记录已失效')
        store = self.app.FIREFLY_PROJECT_STORE
        with store._lock:
            canvas, history = store._image_result_download_owner(project_id, queue['node_id'],
                queue['task_id'], queue['history_id'], queue['generation'],
                **({'agent_recovery': True} if agent_recovery else {}))
            queue['node_exists'] = any(n.get('id') == queue['node_id'] for n in canvas.get('nodes', []))
            slots = {i['id']: i for i in history.get('result_download_slots', (history.get('download') or {}).get('items', []))}
            for item in queue['items']:
                if item.get('url') and (item['id'] not in slots or any(
                        slots[item['id']].get(k) != item.get(k) for k in ('index', 'output_id'))):
                    raise InvalidMutation('原结果槽身份已失效')
            if str(queue['task_id']).startswith('agent_img_'):
                original = queue.get('history') or {}
                if any(not original.get(k) or original.get(k) != history.get(k)
                       for k in ('op_id', 'source_node_id')):
                    raise InvalidMutation('无法确认原 Agent 操作归属')
                from app.routers.api_project_library import durable_project_image_task
                from app.routers.api_agent_tools import recovered_generation_writer
                if recovered_generation_writer(project_id, durable_project_image_task(canvas, queue['task_id']) or {}) is None:
                    raise InvalidMutation('无法确认原 Agent 操作归属')

    def project_queues(self, project_id):
        folder = Path(self.app.FIREFLY_PROJECT_STORE.image_result_download_queue_path(
            project_id, 'generation-' + '0' * 32)).parent
        for path in folder.glob('generation-*.json'):
            try:
                queue = self.load(path.stem, project_id)
                self.validate(queue, project_id)
            except (ProjectNotFound, InvalidMutation):
                # Orphaned ownership is local to a group; corrupt queues and IO failures must stay visible.
                continue
            yield queue

    def sync_saved(self, queue, canvas):
        history = next((h for h in canvas.get('history', []) if h.get('id') == queue['history_id']), {})
        outputs = history.get('outputs') or []
        known = {i.get('output', {}).get('output_id') for i in queue['items'] if i.get('output')}
        if queue['items'] and all('index' not in i for i in queue['items']):
            # Legacy queues omitted inline results; only durable occurrence orders can fill that gap.
            saved = [o.get('output_order', n) for n, o in enumerate(outputs) if o.get('output_id') not in known]
            start = max(saved, default=-1) + 1
            for n, item in enumerate(queue['items']):
                item['index'] = item.get('output', {}).get('output_order', start + n)
        for position, output in enumerate(outputs):
            if output.get('output_id') in known:
                continue
            index = output.get('output_order', position)
            # Restartable slots preserve their own identity even when siblings finish out of order.
            item = next((i for i in queue['items'] if not i.get('output') and (
                i.get('index') == index if i.get('candidate_index') is None
                else i.get('output_id') == output.get('output_id'))), None)
            if item is None:
                item = {'id': uuid.uuid4().hex, 'index': index}
                queue['items'].append(item)
            item.update(output=copy.deepcopy(output), status='succeeded', error='')
        queue['items'].sort(key=lambda i: i.get('index', 0))
        return queue

    def public(self, queue):
        now = time.time()
        items = []
        for position, item in enumerate(queue['items']):
            status = 'succeeded' if item.get('output') else item.get('status', 'pending')
            if queue.get('status') == 'unavailable' and status != 'succeeded':
                status = 'unavailable'
            items.append({'id': item['id'], 'index': item.get('index', position),
                'output_id': item.get('output', {}).get('output_id') or item.get('output_id'),
                'status': status, 'remaining_seconds': max(0, int(item['expires_at'] - now)) if item.get('expires_at') else None,
                'expiry_estimated': item.get('expiry_estimated', False), 'error': item.get('error', ''),
                'can_retrieve': bool(item.get('url')) and status in {'pending', 'failed', 'expired'},
                'downloaded_bytes': item.get('downloaded_bytes'), 'total_bytes': item.get('total_bytes', item.get('expected_bytes')),
                'transport_metrics': copy.deepcopy(item.get('transport_metrics'))})
            if (status in {'downloading', 'retrying'} and item.get('estimated_bytes')
                    and not items[-1]['total_bytes'] and not item.get('expected_bytes')):
                items[-1]['estimated_bytes'] = item['estimated_bytes']
            # #581: index orders the settled list; it does not identify the generating candidate.
            if 'candidate_index' in item:
                items[-1]['candidate_index'] = item['candidate_index']
        active = [i for i in queue['items'] if not i.get('output') and i.get('expires_at')]
        expiry = min((i['expires_at'] for i in active), default=None)
        return {'history_id': queue['history_id'], 'project_id': queue['project_id'],
                'node_id': queue['node_id'], 'node_exists': queue.get('node_exists', True),
                'task_id': queue['task_id'], 'items': items,
                'status': queue.get('status', 'generated_pending_download'), 'expires_at': expiry,
                'remaining_seconds': max(0, int(expiry - now)) if expiry else None,
                'downloaded': sum(i['status'] == 'succeeded' for i in items),
                'total': len(items), 'error': queue.get('error', ''),
                'expiry_estimated': any(i.get('expiry_estimated', False) for i in active),
                'upstream_task_id': queue.get('upstream_task_id', '')}

    @staticmethod
    def select(queue, item_ids):
        known = {i['id']: i for i in queue['items']}
        if item_ids is not None and (not isinstance(item_ids, list) or not item_ids
                or any(type(i) is not str for i in item_ids) or len(set(item_ids)) != len(item_ids)
                or not set(item_ids) <= known.keys()):
            raise InvalidMutation('结果标识无效或不属于本次生成')
        return [item_id for item_id in (known if item_ids is None else item_ids)
                if not known[item_id].get('output') and known[item_id].get('url')
                and known[item_id].get('status') not in {'retired', 'unavailable'}]

    @staticmethod
    def generation_pending(queue, canvas):
        from app.routers.api_project_library import _agent_image_receipt, _image_poll_receipt, _image_slot_unresolved, durable_project_image_task
        task_id = queue['task_id']
        covered = {item.get('candidate_index') for item in queue['items']}
        if task_id.startswith('agent_img_'):
            task = durable_project_image_task(canvas, task_id, for_poll=True)
            receipt = _agent_image_receipt(task, canvas) if task else None
            if not receipt:
                return False
            # Cold settlement owns the original journal. While live, only an accepted
            # sibling outside this sidecar blocks the existing Agent download workflow.
            from app.core import CANVAS_TASK_LOCK, CANVAS_TASKS
            with CANVAS_TASK_LOCK:
                live = task_id in CANVAS_TASKS
            return task['status'] != 'pending' or not live or any(
                int(index) not in covered and slot.get('task_id') and _image_slot_unresolved(slot)
                for index, slot in receipt['slots'].items()
            )
        receipt = _image_poll_receipt(canvas, task_id)
        if not receipt:
            return False
        # The sidecar owns downloads, not a sibling's accepted provider request.
        slots = receipt['slots']
        count = (queue['history'].get('request_payload') or {}).get('n', 1)
        return any(i not in covered and not slots.get(str(i), {}).get('settled') for i in range(count))

    async def checkpoint(self, project_id, history, candidates, raw, provider, *, mutate=None, candidate_index=None,
                         soon_reference_edit=False, soon_task_ids=None):
        with self._worker():
            async with self._claim(self.history_writes, (project_id, history['id']), _AsyncClaim):
                return await self._checkpoint(project_id, history, candidates, raw, provider,
                                              mutate=mutate, candidate_index=candidate_index,
                                              soon_reference_edit=soon_reference_edit, soon_task_ids=soon_task_ids)

    async def _checkpoint(self, project_id, history, candidates, raw, provider, *, mutate=None, candidate_index=None,
                          soon_reference_edit=False, soon_task_ids=None):
        remote = [item for item in candidates if item.get('type', 'url') == 'url'
                  and str(item.get('value', '')).startswith(('http://', 'https://'))]
        if not remote:
            return {}
        from app.core import extract_task_id
        from app.services.image_actions import grouped_image_action
        from app.services.providers import _soon_url_auto_provider
        history_id = history['id']
        model = history.get('actual_model') or (history.get('route') or {}).get('model') or history.get('model')
        if not isinstance(model, str) or not model.strip():
            raise InvalidMutation('原生成模型标识缺失')
        opened = await asyncio.to_thread(self.app.project_store_call, 'open_project', project_id)
        with self.guard:
            if self.store.is_image_result_download_retired(project_id, history_id):
                raise InvalidMutation('原生成记录已删除')
            try:
                queue = self.load(history_id, project_id)
                if queue.get('restored'):
                    raise InvalidMutation('请通过原生成记录取回结果')
            except FileNotFoundError:
                if soon_reference_edit:
                    from app.services.providers import _soon_reference_edit_provider
                    invocation_provider = _soon_reference_edit_provider(provider, model)
                    if invocation_provider is provider:
                        raise ResultLinkExpired(EXPIRED)
                else:
                    invocation_provider = _soon_url_auto_provider(provider, model)
                queue = {'history_id': history_id, 'project_id': project_id, 'task_id': history['task_id'],
                         'node_id': history['result_node_id'], 'generation': uuid.uuid4().hex,
                         'provider_id': provider.get('id'), 'model': model,
                         'provider_identity': provider_identity(provider, self.app.api_headers(provider=provider)),
                         'model_identity': provider_identity(provider, self.app.api_headers(provider=provider, model=model), model=model),
                         # Keep saved-config guards separate from the invocation's account/auth/route.
                         'invocation_identity': provider_identity(invocation_provider,
                             self.app.api_headers(provider=invocation_provider, model=model), model=model),
                         **({'soon_reference_edit': True} if soon_reference_edit else {}),
                         **({'layer_split': True} if grouped_image_action((history.get('request_payload') or {}).get('image_parameters')) else {}),
                         'projects_identity': self._projects_identity(),
                         'upstream_task_id': (extract_task_id(raw) or '') if isinstance(raw, dict) else '',
                         'items': [], 'history': copy.deepcopy(history),
                         'status': 'generated_pending_download'}
            ids = {}
            now = time.time()
            upstream_id = (extract_task_id(raw) or '') if isinstance(raw, dict) else ''
            self.sync_saved(queue, opened['canvas'])
            start = max((i.get('index', n) for n, i in enumerate(queue['items'])), default=-1) + 1
            for output_index, candidate in enumerate(candidates):
                if candidate_index is not None:
                    prior = next((i for i in queue['items'] if i.get('candidate_index') == candidate_index
                                  and i.get('upstream_output_index') == output_index), None)
                    if prior:
                        ids[id(candidate)] = prior['id']
                        continue
                item_id = uuid.uuid4().hex
                index = start + output_index
                item = {'id': item_id, 'index': index, 'output_id': 'output-' + item_id,
                        'status': 'pending', 'upstream_task_id': upstream_id,
                        'upstream_output_index': output_index}
                if candidate_index is not None:
                    item['candidate_index'] = candidate_index
                if soon_task_ids:
                    # 下载续传可能在原 worker 退出后完成；对账号独立于刷新链接用的查询号。
                    item['soon_task_ids'] = soon_task_ids
                if candidate in remote:
                    item.update(result_metadata(candidate, raw, now))
                    if (requested_format := candidate.get('requested_format')) in TRACKED_IMAGE_OUTPUT_FORMATS:
                        item['requested_format'] = requested_format
                # Inline siblings also own checkpoint slots; journal suspension must not rebind either kind.
                ids[id(candidate)] = item_id
                queue['items'].append(item)
            # URL/expiry checkpoint precedes every GET; only the server-private queue contains URLs.
            self.save(queue)
        write = mutate or self._mutate
        await settle_with_readable_history(write, 'checkpoint_image_result_download', project_id,
                    queue['node_id'], queue['task_id'], history, queue['generation'], self.public(queue))
        await self._mutate('flush', project_id)
        return ids

    def remember_saved(self, history_id, output, item_id, *, project_id=None, generation=None):
        with self.guard:
            queue = self._live_queue(history_id, project_id, generation)
            if generation is None and queue.get('restored'):
                raise InvalidMutation('原取回批次已失效')
            item = next((i for i in queue['items'] if i['id'] == item_id), None)
            if item is None:
                raise InvalidMutation('原结果槽身份已失效')
            output.update(output_id=item['output_id'], output_order=item['index'])
            if item.get('output') != output:
                item.update(output=copy.deepcopy(output), status='succeeded', error='')
                self.save(queue)

    async def _mutate(self, *args, **kwargs):
        return await settle_with_readable_history(self._owned_write, *args, **kwargs)

    async def _owned_write(self, *args, **kwargs):
        from app.services.agent_ops_async import run_blocking_to_completion
        write = self.app.project_store_call
        if len(args) > 3 and str(args[3]).startswith('agent_img_'):
            from app.routers.api_project_library import durable_project_image_task
            from app.routers.api_agent_tools import recovered_generation_writer
            opened = await asyncio.to_thread(write, 'open_project', args[1])
            if opened['canvas'].get('history_unavailable'):
                raise ProjectHistoryUnavailable('history.json 暂不可用，请稍后重试')
            durable = durable_project_image_task(opened['canvas'], args[3])
            write = recovered_generation_writer(args[1], durable) if durable else None
            if write is None:
                raise InvalidMutation('无法确认原 Agent 操作归属')
            if args[0] == 'complete_image_result_download' and getattr(write, 'agent_node_id', None):
                kwargs['layer_agent_node_id'] = write.agent_node_id
        # Cancellation must not let Store.close race a still-running retrieval write (#493).
        return await run_blocking_to_completion(write, *args, **kwargs)

    async def archive_layer_batch(self, project_id, history_id, item_ids, *, refresh=None, generation=None,
                                  agent_recovery=False):
        from app.services.agent_ops_async import run_blocking_to_completion
        with self._worker():
            queue = self._live_queue(history_id, project_id, generation)
            generation = queue['generation']
            results = await asyncio.gather(*(self.archive(history_id, item_id, refresh=refresh,
                project_id=project_id, generation=generation, agent_recovery=agent_recovery) for item_id in item_ids), return_exceptions=True)
            for result in results:
                if isinstance(result, BaseException):
                    raise result
            queue = self._live_queue(history_id, project_id, generation)
            if all(item.get('output') for item in queue['items']):
                return [item['output'] for item in queue['items']]
            if not all(item.get('staged_sha256') for item in queue['items']):
                return []  # Only the requested subset was retrieved.
            return await run_blocking_to_completion(self._import_layer_batch, queue, agent_recovery)

    @staticmethod
    def _receive_key(queue):
        return receive_estimates.key('download', queue.get('provider_id'), queue.get('model'),
                                     queue['history'].get('request_payload'))

    def _import_layer_batch(self, queue, agent_recovery):
        from app.services.layer_split_results import archive_layers, read_layer, MAX_BATCH_BYTES
        project_id, history_id = queue['project_id'], queue['history_id']
        self.validate(queue, project_id, agent_recovery=agent_recovery)
        paths, images = [], []
        for item in queue['items']:
            path = Path(self.store.image_result_download_path(project_id, queue['node_id'], queue['task_id'],
                        history_id, queue['generation'], item['id']))
            if sum(map(len, images)) + path.stat().st_size > MAX_BATCH_BYTES:
                raise ProjectStoreError('图层图片总量过大')
            data = read_layer(path)
            if hashlib.sha256(data).hexdigest() != item['staged_sha256']:
                raise InvalidMutation('图层 SHA256 校验失败')
            images.append(data)
            paths.append(path)
        history = queue['history']
        outputs = archive_layers(self.app.project_store_call, project_id, history['request_payload'], images,
                                 queue['items'], queue['task_id'], history.get('recovered_via'))
        self.validate(queue, project_id, agent_recovery=agent_recovery)
        # One sidecar write, so recovery can see either all normalized outputs or none.
        with self.guard:
            latest = self._live_queue(history_id, project_id, queue['generation'])
            if len(outputs) == 1 and outputs[0].get('svg_attachment'):
                # 两个传输槽只对应一次成图。原始槽仍留在历史中，归档后只发布第一个输出身份。
                latest['items'] = latest['items'][:1]
            for item, output in zip(latest['items'], outputs, strict=True):
                if item['output_id'] != output['output_id']:
                    raise InvalidMutation('原图层结果槽已失效')
                item.update(output=output, status='succeeded', error='')
            self.save(latest)
        for path in paths:
            path.unlink(missing_ok=True)
        # 成组校验、归档通过前，单个暂存文件还不能当成一次成功下载。
        sample_key = self._receive_key(queue)
        for data in images:
            receive_estimates.record_success(getattr(self.app, 'DATA_DIR', None), sample_key, len(data))
        return outputs

    async def archive(self, history_id, item_id, *, refresh=None, agent_recovery=False,
                      project_id=None, generation=None):
        with self._worker():
            return await self._archive(history_id, item_id, refresh=refresh, agent_recovery=agent_recovery,
                                       project_id=project_id, generation=generation)

    async def _archive(self, history_id, item_id, *, refresh=None, agent_recovery=False,
                       project_id=None, generation=None):
        scope = {'agent_recovery': True} if agent_recovery else {}
        owner = self._live_queue(history_id, project_id, generation)
        if generation is None and owner.get('restored'):
            raise InvalidMutation('原取回批次已失效')
        key = (owner['project_id'], history_id)
        item_lock = self._claim(self.locks, (*key, item_id), _AsyncClaim)
        room = self._claim(self.history_limits, key, lambda: _AsyncLimit(4))
        async with item_lock, room:
            queue = self._live_queue(history_id, owner['project_id'], owner['generation'])
            await settle_with_readable_history(asyncio.to_thread, self.validate, queue, queue['project_id'], **scope)
            item = next((i for i in queue['items'] if i['id'] == item_id), None)
            if item is None:
                raise InvalidMutation('原结果槽身份已失效')
            if item.get('output'):
                return item['output']

            def save():
                self._save_item(queue, item)

            def verify_lease():
                self._live_queue(history_id, queue['project_id'], queue['generation'])

            path = Path(await self._mutate('image_result_download_path', queue['project_id'], queue['node_id'],
                                          queue['task_id'], history_id, queue['generation'], item_id, **scope))
            from app.services.agent_ops_async import run_blocking_to_completion
            if item.get('staged_sha256'):
                if path.is_file() and await run_blocking_to_completion(self._digest, path) == item['staged_sha256']:
                    return None
                item.pop('staged_sha256')
                _clear_result_prefix(path, item, save)
            from app.services.image_transport import _capture_image_transport, record_image_decode, _IMAGE_OBSERVATION_SINK
            outer_sink = _IMAGE_OBSERVATION_SINK.get()
            def observe(record):
                if outer_sink is not None:
                    try:
                        outer_sink(record)
                    except Exception:
                        pass
                item.setdefault('transport_metrics', []).append(record)
                item['transport_metrics'] = item['transport_metrics'][-128:]
            sample_key = self._receive_key(queue)
            data_dir = getattr(self.app, 'DATA_DIR', None)
            estimate = await asyncio.to_thread(receive_estimates.lookup_bytes, data_dir, sample_key)
            item.pop('estimated_bytes', None)
            if estimate:
                item['estimated_bytes'] = estimate
            for attempt in range(4):
                await settle_with_readable_history(asyncio.to_thread, self.validate, queue, queue['project_id'], **scope)
                item.update(status='downloading' if attempt == 0 else 'retrying', error='')
                save()
                try:
                    if not item.get('expiry_estimated') and item['expires_at'] <= time.time():
                        raise ResultLinkExpired(EXPIRED)
                    token = _PRIVATE_DOWNLOAD.set(True)
                    try:
                        with _capture_image_transport(observe):
                            response = await stream_result(item['url'], path, item, save, before_request=verify_lease)
                    finally:
                        _PRIVATE_DOWNLOAD.reset(token)
                    from app.core import generated_image_filename, generated_image_has_alpha, validate_generated_image
                    # #722：校验和透明检测都要解码整张图（4K 约 130-165 ms），哈希要读整个文件，都不能占着事件循环。
                    # 取消时要等线程放开文件再退出：一退出就释放结果槽锁，下一次取回会删这个文件，Windows 删不掉打开着的文件。
                    try:
                        started = time.perf_counter()
                        try:
                            params = (queue['history'].get('request_payload') or {}).get('image_parameters') or {}
                            # SVG 含非图片文件，整对校验必须在所有字节落盘之后、首次入库之前完成。
                            if not (queue.get('layer_split') and params.get('svg_layering') is not None):
                                width, height, mime = await run_blocking_to_completion(validate_generated_image, path)
                        finally:
                            record_image_decode(response, 'image', (time.perf_counter() - started) * 1000, path.stat().st_size)
                        digest = await run_blocking_to_completion(self._digest, path)
                        if item.get('sha256') and digest != item['sha256']:
                            raise ProjectStoreError('结果 SHA256 校验失败')
                    except ProjectStoreError:
                        _clear_segments(path, item)
                        _clear_result_prefix(path, item, save)
                        raise
                    if queue.get('layer_split'):
                        # #721: foreground alpha from every slot is needed before even Layer0 can be imported.
                        item.update(staged_sha256=digest, status='succeeded', error='', downloaded_bytes=path.stat().st_size)
                        save()
                        return None
                    alpha = {'has_alpha': True} if await run_blocking_to_completion(generated_image_has_alpha, path) else {}
                    request = queue['history'].get('request_payload') or {}
                    if not alpha and request.get('background') == 'transparent':
                        alpha['transparent_missing'] = True
                    record = await self._mutate('import_image_result_download', queue['project_id'], queue['node_id'],
                        queue['task_id'], history_id, queue['generation'], item_id,
                        generated_image_filename(item.get('index', queue['items'].index(item)), mime), mime, digest, **scope)
                    item['output'] = {'asset_id': record['asset_id'], 'kind': 'image', 'name': record['name'],
                                      'natural_w': width, 'natural_h': height,
                                      'output_id': item.get('output_id', 'output-' + item_id),
                                      'output_order': item.get('index', queue['items'].index(item)),
                                      **validated_image_format_metadata(item.get('requested_format'), mime), **alpha}
                    if ids := item.get('soon_task_ids'):
                        from .soon_native_recovery import record_archived_task_ids
                        record_archived_task_ids(item['output'], ids, queue['task_id'], item.get('candidate_index'))
                    item.update(actual_sha256=digest, status='succeeded', error='', downloaded_bytes=path.stat().st_size)
                    save()
                    path.unlink(missing_ok=True)
                    break
                except ResultLinkExpired:
                    item.update(status='recovering', error=EXPIRED)
                    save()
                    try:
                        if refresh is None or item.get('refreshed'):
                            raise ResultLinkExpired(EXPIRED)
                        verify_lease()
                        with _capture_image_transport(observe):
                            replacement = await refresh(queue, item)
                        item.update(replacement, refreshed=True)
                        _clear_segments(path, item)
                        _clear_result_prefix(path, item, save)
                    except ResultLinkExpired:
                        item.update(status='unavailable', error=EXPIRED)
                        save()
                        raise ResultLinkExpired(EXPIRED) from None
                    except (httpx.HTTPError, ProjectStoreError, OSError):
                        item.update(status='expired', error='原任务查询暂不可用，可重新取回')
                        save()
                        raise ResultRecoveryPending(item['error']) from None
                except download_route.DownloadTooSlow as exc:
                    # Another direct attempt would stall for the same window again (#682).
                    item.update(status='failed', error=str(exc))
                    save()
                    raise
                except (httpx.HTTPError, ProjectStoreError, OSError):
                    if attempt == 3:
                        item.update(status='failed', error='下载失败，可重新取回（不会重新生成、不扣费）')
                        save()
                        raise ProjectStoreError(item['error']) from None
                if attempt < 3:
                    await retry_delay(BACKOFF[attempt])
            else:
                raise ResultLinkExpired(EXPIRED)
            # #771：统计放在重试循环外。续传和分片只能记完整文件，不能记最后一个响应。
            await asyncio.to_thread(receive_estimates.record_success, data_dir, sample_key, item['downloaded_bytes'])
            return item['output']

    @staticmethod
    def _digest(path):
        digest = hashlib.sha256()
        with path.open('rb') as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b''):
                digest.update(chunk)
        return digest.hexdigest()

    async def failed(self, history_id, error, *, generation_failure=None, archived=(),
                     project_id=None, generation=None):
        queue = self._live_queue(history_id, project_id, generation)
        opened = await asyncio.to_thread(self.app.project_store_call, 'open_project', queue['project_id'])
        self.sync_saved(queue, opened['canvas'])
        if self.generation_pending(queue, opened['canvas']):
            return queue
        if not generation_failure and queue['items'] and all(i.get('output') for i in queue['items']):
            # A later write error must not strand a fully archived result as download_failed.
            # A proven provider failure is independent of retrieval and must still be recorded.
            try:
                await self._complete(queue['project_id'], queue)
                queue.update(status='succeeded', error='')
                return queue
            except ProjectStoreError as exc:
                logging.getLogger(__name__).warning('Result retrieval completion deferred history=%s error=%s',
                                                    history_id, type(exc).__name__)
                queue.update(status='generated_pending_download', error='')
                self._save_live(queue)
                return queue
        queue.update(status='download_failed', error=EXPIRED if isinstance(error, ResultLinkExpired) else
                     '下载失败，可重新取回（不会重新生成、不扣费）')
        if generation_failure:
            # Inline siblings have no URL slot. Reserve separate occurrences so an unresolved URL cannot bind to them.
            known = {item.get('output_id') for item in queue['items']}
            next_index = max((item['index'] for item in queue['items']), default=-1) + 1
            for output in archived:
                if output.get('output_id') not in known:
                    item_id = uuid.uuid4().hex
                    queue['items'].append({'id': item_id, 'index': next_index, 'output_id': output['output_id'],
                                           'output': {**output, 'output_order': next_index}})
                    next_index += 1
            outputs = [item['output'] for item in queue['items'] if item.get('output')]
            await self._mutate('publish_image_result_download', queue['project_id'], queue['node_id'], queue['task_id'],
                               history_id, queue['generation'], outputs, self.public(queue),
                               generation_failure=generation_failure)
            self._save_live(queue)
            if all(item.get('output') for item in queue['items']):
                await self._complete(queue['project_id'], queue)
                queue.update(status='succeeded', error='')
        else:
            self._save_live(queue)
            await self._mutate('update_image_result_download', queue['project_id'], queue['node_id'], queue['task_id'],
                               history_id, queue['generation'], self.public(queue))
        return queue

    def discard(self, history_id, *, project_id=None, generation=None):
        # Windows can deny a status read while completion deletes its sidecar (#577).
        with self.guard:
            try:
                queue = self._live_queue(history_id, project_id, generation)
            except (FileNotFoundError, InvalidMutation):
                return
            if generation is not None or not queue.get('restored'):
                Path(self.store.image_result_download_queue_path(queue['project_id'], history_id)).unlink(missing_ok=True)

    async def resume(self, project_id, history_id, *, refresh=None, item_ids=None):
        # Serialize selections, not requests: the second caller must eventually run its own subset.
        with self._worker():
            async with self._claim(self.resume_locks, (project_id, history_id), _AsyncClaim):
                return await self._resume(project_id, history_id, refresh=refresh, item_ids=item_ids)

    async def _resume(self, project_id, history_id, *, refresh=None, item_ids=None):
        if self.root.resolve() != self.app.FIREFLY_PROJECT_STORE.root.resolve():
            raise InvalidMutation('原项目库或生成记录已失效')
        try:
            queue = self.load(history_id, project_id)
        except FileNotFoundError:
            opened = await asyncio.to_thread(self.app.project_store_call, 'open_project', project_id)
            if any(h.get('id') == history_id and (h.get('status') == 'succeeded' or (h.get('partial_generation')
                    and (h.get('download') or {}).get('status') == 'succeeded')) for h in opened['canvas'].get('history', [])):
                return {'history_id': history_id, 'status': 'succeeded'}
            raise
        try:
            self.validate(queue, project_id)
        except ProjectHistoryUnavailable:
            # Startup must not wait indefinitely on a sidecar or discard a paid receipt.
            return self.public(queue)
        except ProjectStoreError:
            return self.public({**queue, 'status': 'unavailable', 'error': '原节点或生成记录已失效'})
        opened = await asyncio.to_thread(self.app.project_store_call, 'open_project', project_id)
        if self.generation_pending(queue, opened['canvas']):
            return self.public(queue)
        selected = self.select(queue, item_ids)
        writer = self._claim(self.history_writes, (project_id, history_id), _AsyncClaim)
        generation = queue['generation']
        try:
            async with writer:
                opened = await self._mutate('prepare_image_result_download', project_id, queue['node_id'], queue['task_id'],
                                   history_id, queue['generation'], self.public(queue))
                with self.guard:
                    queue = self._live_queue(history_id, project_id, generation)
                    queue.update(status='generated_pending_download', error='')
                    self.sync_saved(queue, opened)
                    self.save(queue)
                await self._mutate('update_image_result_download', project_id, queue['node_id'], queue['task_id'],
                                   history_id, queue['generation'], self.public(queue))
            if queue.get('layer_split'):
                await self.archive_layer_batch(project_id, history_id, selected, refresh=refresh, generation=generation)
            else:
                results = await asyncio.gather(*(self._retrieve_one(project_id, history_id, item_id, refresh, writer, generation)
                                                 for item_id in selected), return_exceptions=True)
                for result in results:
                    if isinstance(result, BaseException):
                        raise result
            async with writer:
                with self.guard:
                    queue = self._live_queue(history_id, project_id, generation)
                    incomplete = any(not i.get('output') and i.get('status') != 'retired' for i in queue['items'])
                    if incomplete:
                        errors = [i['error'] for i in queue['items'] if i.get('error')]
                        queue.update(status='download_failed' if errors else 'generated_pending_download',
                                     error=errors[0] if errors else '')
                        self.save(queue)
                if not incomplete:
                    return await self._complete(project_id, queue)
                canvas = await self._mutate('update_image_result_download', project_id, queue['node_id'], queue['task_id'],
                                           history_id, queue['generation'], self.public(queue))
                await self._mutate('flush', project_id)
                await self.app.manager.broadcast_canvas_updated(project_id, int(canvas['updated_at']))
                return self.public(queue)
        except (ProjectStoreError, OSError, httpx.HTTPError) as exc:
            try:
                return self.public(await self.failed(history_id, exc, project_id=project_id, generation=generation))
            except (FileNotFoundError, ProjectStoreError):
                # Missing histories or unprovable ownership must never resurrect user-deleted state.
                return self.public({**queue, 'status': 'unavailable', 'error': '原节点或生成记录已失效'})

    async def _retrieve_one(self, project_id, history_id, item_id, refresh, writer, generation):
        try:
            await self.archive(history_id, item_id, refresh=refresh, project_id=project_id, generation=generation)
        except (ProjectStoreError, OSError, httpx.HTTPError):
            return
        async with writer:
            queue = self._live_queue(history_id, project_id, generation)
            outputs = [i['output'] for i in queue['items'] if i.get('output')]
            canvas = await self._mutate('publish_image_result_download', project_id, queue['node_id'], queue['task_id'],
                                        history_id, queue['generation'], outputs, self.public(queue))
            await self._mutate('flush', project_id)
            await self.app.manager.broadcast_canvas_updated(project_id, int(canvas['updated_at']))

    async def _complete(self, project_id, queue):
        history_id = queue['history_id']
        outputs = [item['output'] for item in queue['items'] if item.get('output')]
        history = {**queue['history'], 'status': 'succeeded', 'outputs': outputs,
                   'completed_at': round(time.time() * 1000), 'download': {**self.public(queue), 'status': 'succeeded'}}
        canvas = await self._mutate('complete_image_result_download', project_id, queue['node_id'], queue['task_id'],
                                   history_id, queue['generation'], outputs, history)
        history = next(h for h in canvas.get('history', []) if h.get('id') == history_id)
        from app.core import CANVAS_TASKS, CANVAS_TASK_LOCK
        from app.routers.api_project_library import durable_project_image_result
        with CANVAS_TASK_LOCK:
            task = CANVAS_TASKS.get(queue['task_id'])
            if task and task.get('project_id') == project_id:
                task.update(status=history['status'], error=history.get('error', ''), updated_at=time.time(),
                    download=history['download'], result=durable_project_image_result(project_id, canvas,
                        {'history_record': history, 'result_node_id': queue['node_id']}))
        await self._mutate('flush', project_id)
        self.discard(history_id, project_id=project_id, generation=queue['generation'])
        if history['status'] == 'failed' and history.get('partial_generation') and history.get('outputs'):
            from app.services.agent_batch import settle_partial_retrieval
            settle_partial_retrieval(self.store, project_id, history)
        await self.app.manager.broadcast_canvas_updated(project_id, int(canvas['updated_at']))
        return {'history_id': history_id, 'status': 'succeeded'}

    async def startup(self, *, refresh=None):
        if self.root.exists():
            for path in self._paths():
                try:
                    queue = self.load(path.stem, path.parent.parent.name)
                    await self.resume(queue['project_id'], queue['history_id'], refresh=refresh)
                except (OSError, ValueError, ProjectStoreError) as exc:
                    logging.getLogger(__name__).warning('Result retrieval startup skipped history=%s error=%s',
                                                        path.stem, type(exc).__name__)


_instances = {}
_instances_guard = threading.Lock()


def active_retrieval_count(store):
    if store is None:
        return 0
    with _instances_guard:
        queue = _instances.get(str(store.root))
    if queue is None or queue.store is not store:
        return 0
    with queue.guard:
        return len(queue.active)


def downloads(app):
    root = str(app.FIREFLY_PROJECT_STORE.root)
    with _instances_guard:
        if root not in _instances or _instances[root].store is not app.FIREFLY_PROJECT_STORE:
            _instances[root] = ResultDownloads(root, app)
        return _instances[root]
