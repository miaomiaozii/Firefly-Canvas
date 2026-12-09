"""Direct-first result downloads with one fallback through the system proxy (#682)."""
from __future__ import annotations

import asyncio
import logging
import urllib.parse
import urllib.request
from contextvars import ContextVar

import httpx

from firefly_projects import ProjectStoreError

# Measured on v3b.fal.media (#682): the direct trickle reached ~83 KB per 30 s, so a 64 KB floor would
# keep it and let an 8 MB original outlive the 30-minute task deadline. 256 KB / 30 s still finishes
# such an original in about 16 minutes.
DIRECT_STALL_SECONDS = 30.0
DIRECT_STALL_BYTES = 256 * 1024

_PROXY_SCHEMES = ('http', 'https', 'socks5', 'socks5h')
_PROBE = ContextVar('result_download_probe', default=None)
_log = logging.getLogger(__name__)


class DownloadTooSlow(ProjectStoreError):
    pass


class _DirectStalled(Exception):
    def __init__(self, cause=None):
        super().__init__('direct result download stalled')
        self.cause = cause


class _Probe:
    def __init__(self, scope):
        self._scope = scope
        self._window = 0
        self.total = 0
        self.armed = False

    def _rearm(self):
        self._window = 0
        self._reschedule(asyncio.get_running_loop().time() + DIRECT_STALL_SECONDS)

    def _reschedule(self, when):
        # Parallel segments can still report bytes while the scope is expiring or already left.
        if not self._scope.expired():
            try:
                self._scope.reschedule(when)
            except RuntimeError:
                pass

    def request_started(self):
        # Armed on the wire, not while waiting for DNS or a shared per-host slot.
        if not self.armed:
            self.armed = True
            self._rearm()

    def received(self, count):
        self.total += count
        self._window += count
        if self._window >= DIRECT_STALL_BYTES:
            self._rearm()

    def finished(self):
        self._reschedule(None)


def request_started():
    if (probe := _PROBE.get()) is not None:
        probe.request_started()


def received(count):
    if (probe := _PROBE.get()) is not None:
        probe.received(count)


def transfer_finished():
    """Local assembly after the last byte must not count as a slow direct route."""
    if (probe := _PROBE.get()) is not None:
        probe.finished()


def proxy_for(url):
    """System/environment proxy that urllib would use for this URL, or None.

    Deliberately ignores the global ``upstream_direct`` preference and the provider's
    ``image_bypass_system_proxy``: those govern calls to the model provider, while a result image
    whose direct download stalls goes through the system proxy because users asked for faster
    downloads (#682).
    """
    parsed = urllib.parse.urlsplit(url)
    host = parsed.hostname or ''
    try:
        proxies = urllib.request.getproxies()
        if not host or urllib.request.proxy_bypass(host):
            return None
    except (OSError, ValueError):
        return None
    proxy = proxies.get(parsed.scheme) or proxies.get('all')
    if not proxy:
        return None
    if '://' not in proxy:
        proxy = f'http://{proxy}'
    return proxy if urllib.parse.urlsplit(proxy).scheme.lower() in _PROXY_SCHEMES else None


def proxied(resolve):
    """Resolve hook for the proxy route.

    The public-address check still runs locally and rejects private or loopback targets, but the
    proxy resolves the host again and the connection cannot be pinned to the checked IP. A DNS
    answer that changes between the two lookups is a known residual risk of the fallback (#682):
    被 DNS 重绑定时，代理可能连到本机或内网；这条路线只允许 GET、不带凭据，响应必须是图片。
    """
    async def public_only(url):
        await resolve(url)
        return url, {}, {}

    return public_only


async def direct_then_proxy(url, direct, via_proxy):
    """Run ``direct()``; if it stalls or cannot connect, run ``via_proxy(proxy)`` once."""
    try:
        async with asyncio.timeout(None) as scope:
            probe = _Probe(scope)
            token = _PROBE.set(probe)
            try:
                return await direct()
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                if probe.total:
                    raise
                raise _DirectStalled(exc) from exc
            finally:
                _PROBE.reset(token)
    except TimeoutError:
        if not scope.expired():
            raise
        cause = None
    except _DirectStalled as stalled:
        cause = stalled.cause
    proxy = proxy_for(url)
    if proxy is None:
        if cause is not None:
            raise cause
        raise DownloadTooSlow(
            f'结果下载过慢：直连 {DIRECT_STALL_SECONDS:g} 秒内不足 {DIRECT_STALL_BYTES // 1024} KB，'
            '且未配置系统代理；可重新取回（不会重新生成、不扣费）')
    _log.warning('Direct result download %s; retrying once through the system proxy (#682)',
                 'could not connect' if cause is not None else 'stalled')
    return await via_proxy(proxy)
