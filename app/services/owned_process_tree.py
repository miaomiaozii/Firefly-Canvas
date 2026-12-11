"""Terminate the process tree of a child owned by the caller (#239, #696)."""
from __future__ import annotations

import asyncio
import logging
import os
import subprocess
from collections.abc import Callable
from contextlib import suppress
from time import monotonic

logger = logging.getLogger(__name__)

TREE_KILL_SECONDS = 5.0


def _run_owned_tree_termination(pid: int, is_running: Callable[[], bool], deadline: float) -> bool:
    # A queued worker must not target a PID after the owner has observed its exit or timed out.
    remaining = deadline - monotonic()
    if remaining <= 0 or not is_running():
        return False
    if os.name == 'nt':
        # The .cmd wrapper and the interpreter it starts must be stopped together.
        subprocess.run(['taskkill', '/PID', str(pid), '/T', '/F'], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=remaining, check=True)
        return True
    with suppress(Exception):
        import psutil  # optional on POSIX
        for child in psutil.Process(pid).children(recursive=True):
            if monotonic() >= deadline:
                break
            with suppress(psutil.Error):
                child.kill()
    return False


async def kill_owned_process_tree(
    process: asyncio.subprocess.Process | subprocess.Popen, *, is_running: Callable[[], bool],
) -> None:
    """Signal a live owned tree; let each caller wait for its root with its own budget."""
    if not is_running():
        return
    pid = getattr(process, 'pid', None)
    if pid is not None and pid > 0:
        deadline = monotonic() + TREE_KILL_SECONDS
        try:
            async with asyncio.timeout(TREE_KILL_SECONDS):
                if await asyncio.to_thread(_run_owned_tree_termination, pid, is_running, deadline):
                    return
        except Exception:
            if is_running():
                logger.warning('Failed to kill owned process tree (pid=%s)', pid)
    if is_running():
        with suppress(Exception):
            process.kill()
