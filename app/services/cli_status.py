"""On-demand CLI status for the same-origin settings status routes (#696)."""
from __future__ import annotations

import asyncio
import logging
from contextlib import suppress
from time import monotonic

from app.core import BASE_DIR

from .owned_process_tree import kill_owned_process_tree

logger = logging.getLogger(__name__)

CLI_STATUS_TTL_SECONDS = 5.0
CLI_STATUS_REAP_SECONDS = 1.0
CLI_HELP_TIMEOUT_SECONDS = 20


class CliStatusCheck:
    def __init__(self, host):
        self._host = host
        self._task = None
        self._last_checked = None
        self._checked_at = 0.0

    async def read(self, probe):
        if self._last_checked is not None and monotonic() - self._checked_at < CLI_STATUS_TTL_SECONDS:
            return self._last_checked
        # No await before publishing the task: concurrent requests on this app loop join it.
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._refresh(probe))
        # Closing one settings page must not cancel a check another page is waiting for.
        return await asyncio.shield(self._task)

    async def _refresh(self, probe):
        try:
            result = await probe()
        except Exception as exc:
            # Type only, no message or traceback: they can carry executable paths and CLI output (#696).
            logger.warning('CLI status probe failed (cli=%s, error=%s)', self._host, type(exc).__name__)
            result = {'probe_status': 'error', 'message': 'CLI 状态检查失败。'}
        if result.get('probe_status') in ('timeout', 'error'):
            return {**result, 'last_checked': self._last_checked}
        self._last_checked = {**result, 'probe_status': 'checked'}
        self._checked_at = monotonic()
        return self._last_checked


async def read_cli_status(app, host, probe):
    checks = getattr(app.state, 'cli_status_checks', None)
    if checks is None:
        checks = app.state.cli_status_checks = {}
    if host not in checks:
        checks[host] = CliStatusCheck(host)
    return await checks[host].read(probe)


async def run_cli_status_command(exe, *args, timeout):
    proc = await asyncio.create_subprocess_exec(exe, *args, cwd=BASE_DIR,
                                               stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        return proc.returncode, stdout, stderr
    except (Exception, asyncio.CancelledError):
        # Not only a timeout: any failed wait leaves the child (and its descendants) running (#739).
        if proc.returncode is None:
            # Give the shared tree killer its own deadline before the original pipe/reap wait.
            await kill_owned_process_tree(proc, is_running=lambda: proc.returncode is None)
            with suppress(TimeoutError):
                await asyncio.wait_for(proc.wait(), timeout=CLI_STATUS_REAP_SECONDS)
        raise
