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
import traceback

CLIENT_DISCONNECTS = (ConnectionAbortedError, ConnectionResetError, BrokenPipeError)
# server_close 切断连接后处理器会看到的 socket 错误：10038 套接字已失效，10053/10054 连接被中止或重置。
# Windows 上切断后再写是 10058，Python 映射成 BrokenPipeError，已在 ConnectionError 里。
_CLOSE_WINERRORS = frozenset({10038, 10053, 10054})


class QuietServerMixin:
    """Put before a socketserver.ThreadingMixIn server class.

    Client disconnects are dropped. Any other handler exception lands in ``handler_errors`` and
    makes ``server_close()`` raise AssertionError with its traceback, so a handler bug cannot turn
    green just because nothing prints it any more. A test that expects handler exceptions sets
    ``allow_handler_errors = True`` and asserts on ``handler_errors`` itself.

    ``server_close()`` returns only after every handler thread has finished; a thread still running
    after ``join_seconds`` makes it raise AssertionError with that thread's stack. A handler that paces
    or waits should wait on ``closing`` (set when server_close starts) instead of time.sleep.
    """

    allow_handler_errors = False
    # 只兜住卡在非 socket 等待上的处理线程；正常情况下 server_close 切断连接后几毫秒内就收齐了。
    join_seconds = 10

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
            # 在锁内启动再登记：server_close 的快照里不会有未启动的线程，
            # 线程退出时注销也要拿这把锁，所以不会先于登记发生。
            thread.start()
            self._live[thread] = request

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
        # 收尾切断连接引起的 socket 错误不算处理器的错；其他 OSError（如 FileNotFoundError）照记。
        if self.closing.is_set() and (isinstance(error, ConnectionError)
                                      or getattr(error, 'winerror', None) in _CLOSE_WINERRORS):
            return
        self.handler_errors.append(error)

    def server_close(self):
        super().server_close()
        with self._live_lock:
            # 只有第一次调用收线程、做判定；stop() 之后 with 退出还会再调一次，不能重复等待和报错。
            if self.closing.is_set():
                return
            self.closing.set()
            live = dict(self._live)
        # keep-alive 连接上的处理线程会一直阻塞在 readline，直到客户端关连接；不切断就等不到它们。
        for request in live.values():
            try:
                request.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        deadline = time.monotonic() + self.join_seconds
        for thread in live:
            thread.join(max(0.0, deadline - time.monotonic()))
        problems = []
        stuck = [thread for thread in live if thread.is_alive()]
        if stuck:
            frames = sys._current_frames()
            problems.append(f'handler threads outlived server_close() after {self.join_seconds}s:')
            for thread in stuck:
                frame = frames.get(thread.ident)
                stack = ''.join(traceback.format_stack(frame)) if frame is not None else '  (no frame)\n'
                problems.append(f'--- {thread.name}\n{stack}')
        if self.handler_errors and not self.allow_handler_errors:
            problems.append(f'{len(self.handler_errors)} handler error(s); set allow_handler_errors '
                            'if the test expects them:')
            problems.extend(''.join(traceback.format_exception(error)) for error in self.handler_errors)
        if problems:
            raise AssertionError('\n'.join(problems))

    def stop(self):
        """Teardown for a server whose serve_forever() thread has been started."""
        self.shutdown()
        self.server_close()


class QuietThreadingHTTPServer(QuietServerMixin, http.server.ThreadingHTTPServer):
    pass


class QuietThreadingTCPServer(QuietServerMixin, socketserver.ThreadingTCPServer):
    pass
