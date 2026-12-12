"""In-process test servers that never write to stderr and never outlive their test (#755).

socketserver's default handle_error prints a traceback to sys.stderr. When that happens between two
pytest items, sys.stderr is the raw cp936 stream while fd 2 already points at pytest's UTF-8 capture
file, and every later item in the shard fails to read its capture. Daemon handler threads make this
likely: socketserver._Threads skips them, so server_close() never waits for them.
"""
import http.server
import socket
import socketserver
import sys
import threading
import time

CLIENT_DISCONNECTS = (ConnectionAbortedError, ConnectionResetError, BrokenPipeError)
# 只兜住卡在非 socket 等待上的处理线程；正常情况下 server_close 切断连接后几毫秒内就收齐了。
_JOIN_SECONDS = 10


class QuietServerMixin:
    """Put before a socketserver.ThreadingMixIn server class.

    Non-disconnect handler exceptions land in ``handler_errors``; whether they fail the test is up to
    the test. ``server_close()`` returns only after every handler thread has finished, so a handler that
    paces or waits should wait on ``closing`` (set when server_close starts) instead of time.sleep.
    """

    def __init__(self, *args, **kwargs):
        self.handler_errors = []
        self.closing = threading.Event()
        self._live_lock = threading.Lock()
        self._live = {}
        super().__init__(*args, **kwargs)

    def process_request(self, request, client_address):
        # 自己登记线程：ThreadingMixIn 不跟踪 daemon 线程，而 daemon 才不会在子进程里挡住解释器退出。
        thread = threading.Thread(target=self.process_request_thread, args=(request, client_address),
                                  daemon=True)
        with self._live_lock:
            if self.closing.is_set():
                self.shutdown_request(request)
                return
            self._live[thread] = request
        thread.start()

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            with self._live_lock:
                self._live.pop(threading.current_thread(), None)

    def handle_error(self, request, client_address):
        error = sys.exc_info()[1]
        if isinstance(error, CLIENT_DISCONNECTS):
            return
        # server_close 主动切断连接引起的 socket 错误是收尾本身造成的，不算处理器的错。
        if self.closing.is_set() and isinstance(error, OSError):
            return
        self.handler_errors.append(error)

    def server_close(self):
        super().server_close()
        with self._live_lock:
            self.closing.set()
            live = dict(self._live)
        # keep-alive 连接上的处理线程会一直阻塞在 readline，直到客户端关连接；不切断就等不到它们。
        for request in live.values():
            try:
                request.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        deadline = time.monotonic() + _JOIN_SECONDS
        for thread in live:
            thread.join(max(0.0, deadline - time.monotonic()))
        stuck = sorted(thread.name for thread in live if thread.is_alive())
        if stuck:
            raise AssertionError(f'handler threads outlived server_close() after {_JOIN_SECONDS}s: {stuck}')

    def stop(self):
        """Teardown for a server whose serve_forever() thread has been started."""
        self.shutdown()
        self.server_close()


class QuietThreadingHTTPServer(QuietServerMixin, http.server.ThreadingHTTPServer):
    pass


class QuietThreadingTCPServer(QuietServerMixin, socketserver.ThreadingTCPServer):
    pass
