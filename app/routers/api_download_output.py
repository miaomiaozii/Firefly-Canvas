"""Router: /api/download-output domain (auto-split from main.py)."""
from __future__ import annotations
import ipaddress
import os
import re
import socket
import ssl
import sys
import time
import urllib.parse

import requests
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask
from urllib3 import HTTPConnectionPool, HTTPSConnectionPool
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.exceptions import HTTPError as UpstreamHTTPError, LocationParseError, NewConnectionError
from urllib3.util import Timeout, parse_url

from firefly_projects import ProjectNotFound
from app.core import (
    ensure_same_origin_request,
    filename_from_media_url,
    rewrite_runninghub_file_url,
    sanitize_export_filename,
)
from app.media_responses import SafeMediaFileResponse, media_response_headers
from app.media_types import MEDIA_PROBE_BYTES, UNKNOWN_MEDIA_TYPE, sniff_media_type
from app.project_activity import (
    ProjectCleanupActive,
    assert_project_owner_admissible,
    project_lifecycle_lock,
)
from app.project_downloads import ProjectMediaFileResponse
from app.services import local_media_file_by_basename as _service_local_media_file_by_basename

_app_main = sys.modules.get(os.environ.get('FIREFLY_MAIN_MODULE', '')) or sys.modules.get('main') or sys.modules['__main__']
local_media_file_by_basename = (
    getattr(_app_main, 'local_media_file_by_basename', None) or _service_local_media_file_by_basename
)
router = APIRouter()

_MAX_DOWNLOAD_REDIRECTS = 5
_REDIRECT_STATUSES = {301, 302, 303, 307, 308}
_IPV6_PUBLIC_UNICAST = ipaddress.ip_network('2000::/3')
# Be conservative about protocol assignments and transition addresses across Python versions.
_NON_ORIGIN_NETWORKS = tuple(map(ipaddress.ip_network, (
    '192.0.0.0/24', '192.88.99.0/24', '2001::/23', '2002::/16', '3fff::/20',
)))


class _UnsafeDownloadTarget(ValueError):
    pass


def _validate_url_text(url):
    if any(ord(char) < 32 or ord(char) == 127 for char in url):
        raise _UnsafeDownloadTarget


def _download_target(url):
    _validate_url_text(url)
    url = url.strip()
    try:
        authority = urllib.parse.urlsplit(url).netloc
        target = parse_url(url)
    except (ValueError, LocationParseError) as exc:
        raise _UnsafeDownloadTarget from exc
    if (
        not authority or any(char.isspace() or char in '@%\\' for char in authority)
        or target.scheme not in ('http', 'https') or not target.host or target.port == 0
    ):
        raise _UnsafeDownloadTarget
    return target


def _public_address(address):
    return (
        address.is_global and not address.is_multicast and not address.is_reserved
        and (address.version == 4 or address in _IPV6_PUBLIC_UNICAST)
        and not any(address in network for network in _NON_ORIGIN_NETWORKS)
    )


def _resolve_public_addresses(host, port):
    entries = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
    addresses = {}
    for family, _, _, _, sockaddr in entries:
        try:
            ip = ipaddress.ip_address(sockaddr[0])
        except ValueError as exc:
            raise _UnsafeDownloadTarget from exc
        if (family, ip.version) == (socket.AF_INET, 4):
            pinned = (str(ip), port)
        elif (family, ip.version) == (socket.AF_INET6, 6) and not (ip.scope_id or sockaddr[3]):
            pinned = (str(ip), port, 0, 0)
        else:
            raise _UnsafeDownloadTarget
        if not _public_address(ip):
            raise _UnsafeDownloadTarget
        addresses[family, pinned] = None
    if not addresses:
        raise _UnsafeDownloadTarget
    return tuple(addresses)


class _PinnedConnection:
    def __init__(self, *args, pinned_addresses, **kwargs):
        super().__init__(*args, **kwargs)
        self._pinned_addresses = pinned_addresses

    def _new_conn(self):
        # Leave the origin hostname on the connection for TLS; only the TCP dial uses the approved addresses.
        deadline = time.monotonic() + self.timeout
        last_error = None
        for family, address in self._pinned_addresses:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            sock = None
            try:
                sock = socket.socket(family, socket.SOCK_STREAM, socket.IPPROTO_TCP)
                sock.settimeout(remaining)
                for option in self.socket_options or ():
                    sock.setsockopt(*option)
                sock.connect(address)
                return sock
            except OSError as exc:
                last_error = exc
                if sock is not None:
                    sock.close()
        raise NewConnectionError(self, 'Unable to connect to an approved download address') from last_error


class _PinnedHTTPConnection(_PinnedConnection, HTTPConnection):
    pass


class _PinnedHTTPSConnection(_PinnedConnection, HTTPSConnection):
    pass


class _PinnedHTTPPool(HTTPConnectionPool):
    ConnectionCls = _PinnedHTTPConnection


class _PinnedHTTPSPool(HTTPSConnectionPool):
    ConnectionCls = _PinnedHTTPSConnection


def _request_public_hop(url, headers):
    target = _download_target(url)
    https = target.scheme == 'https'
    port = target.port or (443 if https else 80)
    host = target.host.strip('[]')
    addresses = _resolve_public_addresses(host, port)
    request_headers = requests.utils.default_headers()
    request_headers.update(headers)
    request_headers['Host'] = target.host if target.port is None else f'{target.host}:{port}'

    # A direct per-hop pool never reads proxy settings or reuses a connection checked for another hop.
    pool_type = _PinnedHTTPSPool if https else _PinnedHTTPPool
    tls = {'cert_reqs': ssl.CERT_REQUIRED, 'ca_certs': requests.certs.where()} if https else {}
    with pool_type(host, port, pinned_addresses=addresses, timeout=Timeout(connect=10, read=60), **tls) as pool:
        # The unchecked-in connection stays with the streaming response when the pool closes.
        raw = pool.urlopen(
            'GET', target.request_uri, headers=request_headers, redirect=False, retries=False,
            preload_content=False, decode_content=False, release_conn=False,
        )
    upstream = requests.Response()
    upstream.raw = raw
    upstream.status_code = raw.status
    upstream.headers = requests.structures.CaseInsensitiveDict(raw.headers)
    upstream.url = url
    upstream.reason = raw.reason
    return upstream


def _fetch_public_download(url, headers):
    for hop in range(_MAX_DOWNLOAD_REDIRECTS + 1):
        upstream = _request_public_hop(url, headers)
        if upstream.status_code not in _REDIRECT_STATUSES:
            try:
                upstream.raise_for_status()
            except requests.RequestException:
                upstream.close()
                raise
            return upstream
        try:
            location = upstream.headers.get('location')
            if not location or hop == _MAX_DOWNLOAD_REDIRECTS:
                raise requests.RequestException('Invalid or excessive download redirects')
            _validate_url_text(location)
            url = urllib.parse.urljoin(url, location)
        except ValueError as exc:
            raise _UnsafeDownloadTarget from exc
        finally:
            upstream.close()

@router.get('/api/download-output')
def download_output(request: Request, url: str, name: str='', inline: bool=False):
    # #342：本 GET 有副作用——回收区分支触发过期回收媒体删除（trash_media_preview_path
    # → _cleanup_expired_deleted_media_locked），媒体分支可重写 media/index.json，
    # 远程分支还会对调用方给定 URL 发请求（SSRF 面）。要求显式同源头（Origin/Referer）。
    ensure_same_origin_request(request)
    url = rewrite_runninghub_file_url(url)
    try:
        parsed = urllib.parse.urlparse(url.strip())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail='无效的下载地址') from exc
    segments = parsed.path.split('/')
    project_media_path = (
        not parsed.scheme
        and not parsed.netloc
        and len(segments) in (6, 7)
        and segments[1:3] == ['api', 'project-library']
        and segments[4] == 'media'
        and (len(segments) == 6 or segments[6] == 'preview')
    )
    if project_media_path:
        project_id = urllib.parse.unquote(segments[3])
        asset_id = urllib.parse.unquote(segments[5])
        if project_id and asset_id:
            try:
                assert_project_owner_admissible(project_id)
                with project_lifecycle_lock(project_id):
                    record = _app_main.project_store_call('media_record', project_id, asset_id)
                    media_path = str(record.get('path') or '')
                    if media_path:
                        fallback = os.path.basename(media_path)
                        filename = sanitize_export_filename(os.path.basename(name) if name else record.get('name') or fallback, fallback)
                        return ProjectMediaFileResponse(
                            media_path,
                            project_id=project_id,
                            filename=filename,
                            inline=inline,
                        )
            except ProjectNotFound as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            except ProjectCleanupActive as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
    # #207/#208：回收区预览 URL（/api/project-library/{pid}/trash/media/{aid}/preview）——
    # 「生成详情」面板（回收区收口）里的「下载原图」走这里：默认返回生成原件
    #（view=original，原件缺失回退预览图），文件名取回收区记录（URL 尾段是 preview，不能当下载名）。
    trash_media_path = (
        not parsed.scheme
        and not parsed.netloc
        and len(segments) in (7, 8)
        and segments[1:3] == ['api', 'project-library']
        and segments[4] == 'trash'
        and segments[5] == 'media'
        and (len(segments) == 7 or segments[7] == 'preview')
    )
    if trash_media_path:
        project_id = urllib.parse.unquote(segments[3])
        asset_id = urllib.parse.unquote(segments[6])
        if project_id and asset_id:
            trash_view = urllib.parse.parse_qs(parsed.query).get('view', ['original'])[0]
            if trash_view != 'preview':
                trash_view = 'original'
            try:
                assert_project_owner_admissible(project_id)
                with project_lifecycle_lock(project_id):
                    record = _app_main.project_store_call('trash_media_preview_path', project_id, asset_id, view=trash_view)
                    media_path = str(record.get('path') or '')
                    if media_path:
                        fallback = os.path.basename(media_path)
                        preferred = record.get('filename') or (os.path.basename(name) if name else '')
                        filename = sanitize_export_filename(preferred, fallback)
                        return ProjectMediaFileResponse(
                            media_path,
                            project_id=project_id,
                            filename=filename,
                            inline=inline,
                        )
            except ProjectNotFound as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            except ProjectCleanupActive as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
    path = _app_main.output_file_from_url(url)
    # An external URL must not become a local lookup merely by matching an output basename.
    if not path and not parsed.scheme and not parsed.netloc:
        path = local_media_file_by_basename(filename_from_media_url(url, ''))
    if path:
        filename = sanitize_export_filename(os.path.basename(name) if name else os.path.basename(path), os.path.basename(path))
        return SafeMediaFileResponse(path, filename=filename, inline=inline)
    if parsed.scheme not in ('http', 'https') or not parsed.netloc:
        raise HTTPException(status_code=400, detail='无效的下载地址')
    try:
        upstream_headers = {'User-Agent': 'Firefly-Canvas/1.0', 'Accept-Encoding': 'identity'}
        range_header = request.headers.get('range')
        if range_header:
            upstream_headers['Range'] = range_header
        upstream = _fetch_public_download(url, upstream_headers)
    except _UnsafeDownloadTarget as exc:
        raise HTTPException(status_code=400, detail='无效的下载地址') from exc
    except (OSError, UpstreamHTTPError, requests.RequestException) as exc:
        raise HTTPException(status_code=502, detail='远程文件下载失败') from exc
    return _safe_remote_media_response(upstream, url, name, inline=inline)


def _safe_remote_media_response(upstream, url, name, *, inline):
    fallback = filename_from_media_url(url, 'download.bin')
    filename = sanitize_export_filename(os.path.basename(name) if name else fallback, fallback)
    content_range = upstream.headers.get('content-range') or ''
    content_type = UNKNOWN_MEDIA_TYPE
    prefix_chunks = []
    chunks = iter(upstream.iter_content(chunk_size=MEDIA_PROBE_BYTES))
    try:
        # A nonzero or multipart range cannot independently prove the representation's type.
        # Preserve its bytes and Range headers for download without trusting upstream MIME.
        if upstream.status_code == 200 or (upstream.status_code == 206 and re.fullmatch(r'bytes 0-\d+/(?:\d+|\*)', content_range)):
            buffered = 0
            for chunk in chunks:
                if chunk:
                    prefix_chunks.append(chunk)
                    buffered += len(chunk)
                    if buffered >= MEDIA_PROBE_BYTES:
                        break
            content_type = sniff_media_type(b''.join(prefix_chunks))
    except (OSError, requests.RequestException) as exc:
        upstream.close()
        raise HTTPException(status_code=502, detail='远程文件下载失败') from exc
    headers = media_response_headers(content_type, filename, inline=inline)
    if content_range:
        headers['Content-Range'] = content_range
    if upstream.headers.get('accept-ranges'):
        headers['Accept-Ranges'] = upstream.headers['accept-ranges']

    closed = False

    def close():
        nonlocal closed
        if not closed:
            closed = True
            upstream.close()

    def stream_remote():
        try:
            yield from prefix_chunks
            yield from chunks
        finally:
            close()
    return StreamingResponse(stream_remote(), media_type=content_type, headers=headers,
                             status_code=upstream.status_code, background=BackgroundTask(close))
