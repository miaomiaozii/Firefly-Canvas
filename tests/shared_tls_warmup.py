"""The strict in-memory event loop for offline wire tests, warmed for #699's shared TLS context (#725).

Wire tests (#583, #584) prove request serialization never waits: every select() must be a zero-timeout
poll on an empty selector. The first shared_tls_context() in a process hands CA parsing to a worker and
awaits it on the loop, which that check reports as unexpected I/O. strict_in_memory_runner() is the only
way to get the strict loop, and it finishes the one-time build first, so no caller can forget.
"""
import asyncio
import selectors
import threading

_BUILD_TIMEOUT_SECONDS = 60


class _MemorySelector(selectors.SelectSelector):
    def __init__(self, no_wait):
        super().__init__()
        self.no_wait = no_wait
        self.wake = threading.Event()

    def select(self, timeout=None):
        if self.no_wait is not None:
            assert not self.get_map() and timeout == 0, self.no_wait
            return []
        assert not self.get_map(), 'socket I/O while warming the shared TLS context'
        woken = self.wake.wait(_BUILD_TIMEOUT_SECONDS if timeout is None else timeout)
        assert woken or timeout is not None, 'shared TLS context build did not finish'
        self.wake.clear()
        return []


class _MemoryLoop(asyncio.SelectorEventLoop):
    def __init__(self, no_wait=None):
        self._memory_selector = _MemorySelector(no_wait)
        super().__init__(selector=self._memory_selector)

    # Callers have already denied sockets, and the Windows self-pipe is a loopback socketpair.
    def _make_self_pipe(self):
        pass

    def _close_self_pipe(self):
        pass

    def _write_to_self(self):
        self._memory_selector.wake.set()


def _warm_shared_tls_context():
    from app.services import image_transport

    # Both CA sources: the product passes the client's trust_env, which differs per call site.
    with asyncio.Runner(loop_factory=_MemoryLoop) as runner:
        built = {trust_env: runner.run(image_transport.shared_tls_context(trust_env=trust_env))
                 for trust_env in (True, False)}
    with asyncio.Runner(loop_factory=lambda: _MemoryLoop('shared TLS context still waits after warming')) as runner:
        for trust_env, context in built.items():
            assert runner.run(image_transport.shared_tls_context(trust_env=trust_env)) is context


def strict_in_memory_runner(what):
    """asyncio.Runner whose loop fails on any socket, wait or nonzero poll, reporting ``what``."""
    _warm_shared_tls_context()
    return asyncio.Runner(loop_factory=lambda: _MemoryLoop(f'unexpected I/O or wait in {what}'))
