"""#755: a client that hangs up mid-response leaves stderr silent and no handler error behind."""
import socket
import sys
import threading
from http.server import BaseHTTPRequestHandler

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


def test_client_hang_up_mid_response_stays_off_stderr_755(capfd):
    with _Recording755(('127.0.0.1', 0), _Endless755) as server:
        server.seen, server.sending = [], threading.Event()
        thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
        thread.start()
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
