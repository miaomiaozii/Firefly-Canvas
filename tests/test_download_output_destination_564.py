"""Exercise the #564 download policy with synthetic DNS and an in-memory HTTP wire."""
import gzip
import io
import socket
import ssl
from collections import deque
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from urllib3 import connection

import main  # noqa: F401 - legacy router imports bind their owning app
from app.routers import api_download_output as download


class _WireSocket:
    def __init__(self, wire, family):
        self.wire = wire
        self.family = family
        self.outgoing = bytearray()
        self.incoming = None
        self.header_end = None
        self.closed = False

    def settimeout(self, timeout):
        pass

    def setsockopt(self, *option):
        pass

    def connect(self, address):
        self.wire.dials.append((self.family, address))
        assert self.wire.responses, 'Unexpected connection on the fake wire'
        response = self.wire.responses.popleft()
        if isinstance(response, OSError):
            raise response
        self.header_end = response.index(b'\r\n\r\n') + 4
        self.incoming = io.BytesIO(response)

    def sendall(self, data):
        self.outgoing.extend(data)

    def makefile(self, mode):
        assert mode == 'rb'
        return self.incoming

    def close(self):
        self.closed = True


class _Wire:
    def __init__(self):
        self.dns = {}
        self.lookups = []
        self.dials = []
        self.sockets = []
        self.responses = deque()
        self.tls = []

    def resolve(self, host, port, *, type, proto):
        assert (type, proto) == (socket.SOCK_STREAM, socket.IPPROTO_TCP)
        self.lookups.append((host, port))
        if host not in self.dns:
            raise socket.gaierror('Synthetic name resolution failure')
        return [
            (family, type, proto, '', (ip, port) if family == socket.AF_INET else (ip, port, 0, 0))
            for family, ip in self.dns[host].popleft()
        ]

    def socket(self, family, kind, protocol):
        assert (kind, protocol) == (socket.SOCK_STREAM, socket.IPPROTO_TCP)
        fake = _WireSocket(self, family)
        self.sockets.append(fake)
        return fake

    def wrap_tls(self, **kwargs):
        self.tls.append(kwargs)
        return SimpleNamespace(socket=kwargs['sock'], is_verified=True)

    def response(self, status, body=b'', **headers):
        fields = {'Content-Length': len(body), **headers}
        head = f'HTTP/1.1 {status}\r\n' + ''.join(f'{key}: {value}\r\n' for key, value in fields.items())
        self.responses.append(head.encode('ascii') + b'\r\n' + body)


@pytest.fixture(autouse=True, name='wire')
def _download_wire_564(monkeypatch):
    fake = _Wire()
    monkeypatch.setattr(socket, 'getaddrinfo', fake.resolve)
    monkeypatch.setattr(socket, 'socket', fake.socket)
    monkeypatch.setattr(connection, '_ssl_wrap_socket_and_match_hostname', fake.wrap_tls)
    return fake


_PUBLIC_V4 = (socket.AF_INET, '93.184.215.14')
_PUBLIC_V6 = (socket.AF_INET6, '2606:4700::1')
_PRIVATE_V4 = (socket.AF_INET, '10.0.0.8')


def test_public_http_redirect_and_https_range_keep_origin_and_stream(wire, monkeypatch):
    for scheme in ('http', 'https', 'all'):
        for key in (f'{scheme}_proxy', f'{scheme.upper()}_PROXY'):
            monkeypatch.setenv(key, 'http://proxy.example:8123')
    monkeypatch.setenv('NO_PROXY', '')
    monkeypatch.setenv('no_proxy', '')
    wire.dns['media.example'] = deque([[_PUBLIC_V4]])
    wire.dns['cdn.example'] = deque([[_PUBLIC_V6]])
    wire.response('302 Found', b'not followed as a body', Location='https://cdn.example:8443/video.mp4?part=1')
    wire.response('206 Partial Content', b'A' * (256 * 1024 + 1), **{'Content-Range': 'bytes 0-262144/262146'})

    response = download._fetch_public_download('http://media.example/video.mp4', {'Range': 'bytes=0-262144'})
    try:
        assert response.status_code == 206
        assert response.headers['content-range'] == 'bytes 0-262144/262146'
        assert wire.lookups == [('media.example', 80), ('cdn.example', 8443)]
        assert wire.dials == [
            (socket.AF_INET, (_PUBLIC_V4[1], 80)),
            (socket.AF_INET6, (_PUBLIC_V6[1], 8443, 0, 0)),
        ]
        first, final = wire.sockets
        assert first.closed and not final.closed
        assert first.outgoing.startswith(b'GET /video.mp4 HTTP/1.1\r\n')
        assert final.outgoing.startswith(b'GET /video.mp4?part=1 HTTP/1.1\r\n')
        assert b'\r\nHost: media.example\r\n' in first.outgoing
        assert b'\r\nHost: cdn.example:8443\r\n' in final.outgoing
        assert b'\r\nRange: bytes=0-262144\r\n' in final.outgoing
        assert len(wire.tls) == 1
        assert wire.tls[0]['server_hostname'] == 'cdn.example'
        assert wire.tls[0]['cert_reqs'] == ssl.CERT_REQUIRED
        assert wire.tls[0]['assert_hostname'] is not False
        assert wire.tls[0]['ca_certs'] == download.requests.certs.where()
        assert final.incoming.tell() == final.header_end
        assert [len(chunk) for chunk in response.iter_content(256 * 1024)] == [256 * 1024, 1]
    finally:
        response.close()
    assert all(sock.closed for sock in wire.sockets)


@pytest.mark.parametrize('answer', [
    ['127.0.0.1'], ['169.254.1.1'], ['100.64.1.1'], ['224.0.0.1'], ['192.0.2.1'],
    ['::1'], ['fc00::1'], ['fe80::1'], ['::ffff:10.0.0.8'], ['64:ff9b::a00:8'],
    ['93.184.215.14', '10.0.0.8'], ['93.184.215.14', 'fc00::1'], [],
])
def test_reject_non_public_empty_or_mixed_dns_answers_before_dial(wire, answer):
    wire.dns['media.example'] = deque([[(socket.AF_INET6 if ':' in ip else socket.AF_INET, ip) for ip in answer]])
    with pytest.raises(download._UnsafeDownloadTarget):
        download._fetch_public_download('https://media.example/image.png', {})
    assert wire.lookups == [('media.example', 443)]
    assert not wire.sockets


def test_relative_redirect_rechecks_dns_before_forwarding(wire):
    wire.dns['media.example'] = deque([[_PUBLIC_V4], [_PUBLIC_V4, _PRIVATE_V4]])
    wire.response('307 Temporary Redirect', Location='/other.png')

    with pytest.raises(download._UnsafeDownloadTarget):
        download._fetch_public_download('http://media.example/image.png', {})
    assert wire.lookups == [('media.example', 80)] * 2
    assert wire.dials == [(socket.AF_INET, (_PUBLIC_V4[1], 80))]
    assert wire.sockets[0].closed


@pytest.mark.parametrize('location', [
    'file:///synthetic/image.png', 'ftp://outside.example/image.png', 'https://user@outside.example/image.png',
])
def test_reject_invalid_redirect_target_after_closing_previous_hop(wire, location):
    wire.dns['media.example'] = deque([[_PUBLIC_V4]])
    wire.response('301 Moved Permanently', Location=location)

    with pytest.raises(download._UnsafeDownloadTarget):
        download._fetch_public_download('http://media.example/image.png', {})
    assert wire.lookups == [('media.example', 80)]
    assert len(wire.sockets) == 1 and wire.sockets[0].closed


def test_redirect_limit_closes_last_hop_without_another_resolution(wire):
    attempts = download._MAX_DOWNLOAD_REDIRECTS + 1
    wire.dns['media.example'] = deque([[_PUBLIC_V4]] * attempts)
    for _ in range(attempts):
        wire.response('308 Permanent Redirect', Location='/image.png')
    with pytest.raises(download.requests.RequestException, match='excessive download redirects'):
        download._fetch_public_download('http://media.example/image.png', {})
    assert wire.lookups == [('media.example', 80)] * attempts
    assert len(wire.dials) == attempts
    assert all(sock.closed for sock in wire.sockets)


def test_connection_fallback_only_uses_already_validated_ips(wire):
    wire.dns['media.example'] = deque([[_PUBLIC_V6, _PUBLIC_V4]])
    wire.responses.append(ConnectionRefusedError('synthetic connect failure'))
    wire.response('200 OK', gzip.compress(b'public sample'), **{'Content-Encoding': 'gzip'})

    response = download._fetch_public_download('http://media.example/image.png', {})
    try:
        assert wire.lookups == [('media.example', 80)]
        assert wire.dials == [
            (socket.AF_INET6, (_PUBLIC_V6[1], 80, 0, 0)),
            (socket.AF_INET, (_PUBLIC_V4[1], 80)),
        ]
        assert wire.sockets[0].closed
        assert b''.join(response.iter_content(32)) == b'public sample'
    finally:
        response.close()


@pytest.mark.parametrize('status', ['403 Forbidden', '302 Found'])
def test_http_error_or_missing_location_closes_response(wire, status):
    wire.dns['media.example'] = deque([[_PUBLIC_V4]])
    wire.response(status, b'unneeded body')
    with pytest.raises(download.requests.RequestException):
        download._fetch_public_download('http://media.example/image.png', {})
    assert len(wire.sockets) == 1 and wire.sockets[0].closed


def test_literal_ipv6_keeps_bracketed_host_and_tls_identity(wire):
    family, ip = _PUBLIC_V6
    wire.dns[ip] = deque([[_PUBLIC_V6]])
    wire.response('200 OK', b'sample')

    with download._fetch_public_download(f'https://[{ip}]/image.png', {}) as response:
        assert b''.join(response.iter_content(32)) == b'sample'
    assert wire.lookups == [(ip, 443)]
    assert wire.dials == [(family, (ip, 443, 0, 0))]
    assert f'\r\nHost: [{ip}]\r\n'.encode() in wire.sockets[0].outgoing
    assert wire.tls[0]['server_hostname'] == ip


@pytest.mark.parametrize('failure', ['dns', 'tls'])
def test_route_upstream_failure_does_not_retry_or_expose_url(wire, monkeypatch, failure):
    monkeypatch.setattr(download, 'ensure_same_origin_request', lambda _: None)
    monkeypatch.setattr(download, '_app_main', SimpleNamespace(output_file_from_url=lambda _: None))
    if failure == 'tls':
        wire.dns['media.example'] = deque([[_PUBLIC_V4]])
        wire.response('200 OK', b'not sent without TLS')

        def invalid_certificate(**kwargs):
            wire.tls.append(kwargs)
            raise ssl.SSLCertVerificationError('Synthetic certificate failure')

        monkeypatch.setattr(connection, '_ssl_wrap_socket_and_match_hostname', invalid_certificate)

    with pytest.raises(HTTPException) as failed:
        download.download_output(SimpleNamespace(headers={}), 'https://media.example/image.png?token=SAMPLE')
    assert failed.value.status_code == 502
    assert 'SAMPLE' not in failed.value.detail
    assert wire.lookups == [('media.example', 443)]
    assert len(wire.sockets) == len(wire.tls) == (1 if failure == 'tls' else 0)
    assert all(sock.closed and not sock.outgoing for sock in wire.sockets)


def test_route_preserves_explicit_local_output_and_does_not_alias_external_url(wire, monkeypatch, tmp_path):
    local_url = '/output/sample.png'
    local_path = tmp_path / 'sample.png'
    local_path.write_bytes(b'\x89PNG\r\n\x1a\n' + bytes.fromhex('0000000d4948445200000001000000010802000000'))
    monkeypatch.setattr(download, 'ensure_same_origin_request', lambda _: None)
    monkeypatch.setattr(download, '_app_main', SimpleNamespace(
        output_file_from_url=lambda url: str(local_path) if url == local_url else None,
    ))

    def unexpected_basename(_):
        pytest.fail('Explicit output and external URLs must not use a basename-only lookup')

    monkeypatch.setattr(download, 'local_media_file_by_basename', unexpected_basename)
    request = SimpleNamespace(headers={})
    assert download.download_output(request, local_url).path == str(local_path)
    assert not wire.lookups

    wire.dns['media.example'] = deque([[_PRIVATE_V4]])
    with pytest.raises(HTTPException) as blocked:
        download.download_output(request, 'https://media.example/sample.png')
    assert blocked.value.status_code == 400
    assert wire.lookups == [('media.example', 443)]
    assert not wire.sockets
