"""Private server-side control for the Windows desktop owner's stdin and ready file."""

import asyncio
import os
import sys
import threading
from pathlib import Path

import uvicorn


class DesktopServer(uvicorn.Server):
    """Publish readiness only after this exact process binds its own listener."""

    def __init__(self, config):
        super().__init__(config)
        self._stop = threading.Event()
        self._ready = Path(os.environ["FIREFLY_DESKTOP_READY_FILE"])
        self._restart = self._ready.with_name(self._ready.name + ".restart")
        self._exit = self._ready.with_name(self._ready.name + ".exit")
        self._restart_requested = False

    def _request_stop_marker(self, path):
        if not self.started or self.should_exit or self._stop.is_set():
            raise RuntimeError("The desktop service is not ready to stop.")
        # Only the tray owns the stop pipe and may decide when to replace this child.
        path.touch(exist_ok=False)

    def request_exit(self):
        self._request_stop_marker(self._exit)

    def request_restart(self):
        self._request_stop_marker(self._restart)
        self._restart_requested = True

    def run(self, sockets=None):
        # Preserve the same graceful EOF path for manual and in-page shutdown requests.
        def read_stop():
            os.read(sys.stdin.fileno(), 1)
            self._stop.set()

        threading.Thread(target=read_stop, daemon=True, name="desktop-control").start()
        super().run(sockets=sockets)
        if (self._restart_requested and self._stop.is_set() and not self.force_exit
                and not self.lifespan.shutdown_failed and not self.lifespan.error_occurred):
            # The tray checks this only after the owned process has actually exited.
            self._restart.write_text("clean", encoding="ascii")

    async def startup(self, sockets=None):
        if self._stop.is_set():
            self.should_exit = True
            return
        await super().startup(sockets=sockets)
        if self.started and not self._stop.is_set():
            self._ready.touch(exist_ok=False)
        else:
            self.should_exit = True

    async def main_loop(self):
        async def watch_stop():
            while not self._stop.is_set():
                await asyncio.sleep(0.1)
            self.should_exit = True

        watcher = asyncio.create_task(watch_stop())
        try:
            await super().main_loop()
        finally:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)
