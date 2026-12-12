"""#755: in-process test servers stay off stderr, yet handler bugs and stuck handlers still fail teardown."""
import socket
import sys
import threading
from http.server import BaseHTTPRequestHandler

import pytest

from tests.quiet_server import CLIENT_DISCONNECTS, QuietThreadingHTTPServer

_BODY_755 = 1 << 30
_CHUNK_755 = b'\0' * 65536


class _Endless755(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def do_GET(self):
        self.send_response(200)
        self.send_header('Content-Length', str(_BODY_755))
        self.end_headers()
        self.server.sending.set()
        for _ in range(_BODY_755 // len(_CHUNK_755)):
            self.wfile.write(_CHUNK_755)

    def log_message(self, *_args):
        pass


class _Recording755(QuietThreadingHTTPServer):
    # Without seeing the swallowed exception, an empty stderr could just mean no disconnect happened.
    def handle_error(self, request, client_address):
        self.seen.append(sys.exc_info()[1])
        super().handle_error(request, client_address)


class _Faulty755(BaseHTTPRequestHandler):
    # The response is already out, so only teardown can notice the bug.
    def do_GET(self):
        self.send_response(204)
        self.end_headers()
        raise ValueError('bookkeeping bug 755')

    def log_message(self, *_args):
        pass


class _Stuck755(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.handler_thread = threading.current_thread()
        self.send_response(204)
        self.end_headers()
        # Not a socket wait, so cutting the connection in server_close cannot end it.
        self.server.release.wait(5)

    def log_message(self, *_args):
        pass


def _serve_755(server):
    thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
    thread.start()
    return thread


def _get_755(server):
    with socket.create_connection(server.server_address, timeout=1) as client:
        client.sendall(b'GET / HTTP/1.0\r\n\r\n')
        return client.recv(1024)


def test_client_hang_up_mid_response_stays_off_stderr_755(capfd):
    with _Recording755(('127.0.0.1', 0), _Endless755) as server:
        server.seen, server.sending = [], threading.Event()
        thread = _serve_755(server)
        try:
            with socket.create_connection(server.server_address, timeout=2) as client:
                client.sendall(b'GET /result.png HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n')
                assert server.sending.wait(2)
                # Closing with unread bytes queued makes the OS reset the connection under the writer.
                assert client.recv(1024)
        finally:
            server.stop()
        thread.join(timeout=2)
    assert capfd.readouterr().err == ''
    assert len(server.seen) == 1 and isinstance(server.seen[0], CLIENT_DISCONNECTS), server.seen
    assert server.handler_errors == []


def test_handler_bug_fails_teardown_with_its_traceback_755(capfd):
    server = QuietThreadingHTTPServer(('127.0.0.1', 0), _Faulty755)
    thread = _serve_755(server)
    assert _get_755(server).startswith(b'HTTP/1.0 204')
    with pytest.raises(AssertionError, match='bookkeeping bug 755') as caught:
        server.stop()
    thread.join(timeout=1)
    assert 'Traceback' in str(caught.value) and 'in do_GET' in str(caught.value)
    assert capfd.readouterr().err == ''


def test_allow_handler_errors_keeps_teardown_green_755():
    server = QuietThreadingHTTPServer(('127.0.0.1', 0), _Faulty755)
    server.allow_handler_errors = True
    thread = _serve_755(server)
    assert _get_755(server).startswith(b'HTTP/1.0 204')
    server.stop()
    thread.join(timeout=1)
    assert [str(error) for error in server.handler_errors] == ['bookkeeping bug 755']


def test_stuck_handler_fails_teardown_with_its_stack_755():
    server = QuietThreadingHTTPServer(('127.0.0.1', 0), _Stuck755)
    server.join_seconds, server.release = 0.2, threading.Event()
    thread = _serve_755(server)
    try:
        assert _get_755(server).startswith(b'HTTP/1.0 204')
        with pytest.raises(AssertionError, match='outlived server_close') as caught:
            server.stop()
        assert 'in do_GET' in str(caught.value) and 'release.wait' in str(caught.value)
    finally:
        server.release.set()
    server.handler_thread.join(timeout=1)
    thread.join(timeout=1)
    assert not server.handler_thread.is_alive()
