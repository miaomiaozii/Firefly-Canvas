"""Real `.cmd` -> python -> grandchild fixture for CLI process-tree reaping tests (#696, #739)."""
import asyncio
import os
import sys
from contextlib import asynccontextmanager, suppress
from pathlib import Path

import pytest

from tools.quality_gate import stop_process_id

STUB = Path(__file__).resolve().parent / 'stubs' / 'fake_pi_hang.cmd'


class CmdProcessTree:
    def __init__(self, wrapper_holder, owned):
        self._wrapper_holder = wrapper_holder
        self.owned = owned
        self.ready = asyncio.Event()

    @property
    def wrapper(self):
        return self._wrapper_holder[0]

    async def assert_reaped(self, seconds=1):
        import _winapi

        loop = asyncio.get_running_loop()
        # Windows can acknowledge termination before a descendant's handle signals.
        deadline = loop.time() + seconds
        while True:
            surviving = {name: pid for name, (pid, handle) in self.owned.items()
                         if _winapi.WaitForSingleObject(handle, 0) != _winapi.WAIT_OBJECT_0}
            if not surviving or loop.time() >= deadline:
                break
            await asyncio.sleep(0.02)
        assert not surviving, f'CLI wrapper exited with {self.wrapper.returncode}; descendants survived: {surviving}'
        assert self.wrapper.returncode is not None


@asynccontextmanager
async def cmd_process_tree(monkeypatch, tmp_path):
    """Patch `asyncio.create_subprocess_exec` so launching STUB yields a live, owned process tree.

    Handles are opened before the caller runs so a reused PID can never be mistaken for ours,
    and so a RED run still terminates the survivors on exit.
    """
    import _winapi

    companion = tmp_path / 'companion.pid'
    grandchild = tmp_path / 'grandchild.pid'
    monkeypatch.setenv('FAKE_PI_PIDFILE', str(companion))
    monkeypatch.setenv('FAKE_PI_GRANDCHILD_PIDFILE', str(grandchild))
    monkeypatch.setenv('FAKE_PI_GRANDCHILD', '1')
    monkeypatch.delenv('FAKE_PI_EXIT', raising=False)
    monkeypatch.setenv('PATH', str(Path(sys.executable).parent), prepend=os.pathsep)

    spawn = asyncio.create_subprocess_exec
    wrapper_holder = [None]
    owned = {}
    tree = CmdProcessTree(wrapper_holder, owned)

    async def start_stub(*args, **kwargs):
        if args[0] != str(STUB):
            return await spawn(*args, **kwargs)
        # The fake sidecar only spawns its grandchild after EOF.
        wrapper = wrapper_holder[0] = await spawn(*args, stdin=asyncio.subprocess.DEVNULL, **kwargs)
        deadline = asyncio.get_running_loop().time() + 5
        while asyncio.get_running_loop().time() < deadline:
            for name, path in [('companion', companion), ('grandchild', grandchild)]:
                if name not in owned and path.exists() and (value := path.read_text().strip()):
                    pid = int(value)
                    # Retain the exact child handles so waiting or RED cleanup cannot hit a reused PID.
                    handle = _winapi.OpenProcess(_winapi.SYNCHRONIZE | 0x0001, False, pid)  # PROCESS_TERMINATE
                    owned[name] = (pid, handle)
            if len(owned) == 2:
                assert wrapper.returncode is None
                assert all(_winapi.WaitForSingleObject(handle, 0) == _winapi.WAIT_TIMEOUT
                           for _, handle in owned.values())
                tree.ready.set()
                return wrapper
            await asyncio.sleep(0.02)
        pytest.fail(f'Fake CLI did not start its process tree: {list(owned)}')

    monkeypatch.setattr(asyncio, 'create_subprocess_exec', start_stub)
    try:
        yield tree
    finally:
        wrapper = wrapper_holder[0]
        if wrapper is not None and wrapper.returncode is None and len(owned) != 2:
            # Startup can fail before both PID files are written; the original root is still ours.
            await asyncio.to_thread(stop_process_id, wrapper.pid)
        missed = []
        for pid, handle in reversed(list(owned.values())):
            try:
                if _winapi.WaitForSingleObject(handle, 0) == _winapi.WAIT_TIMEOUT:
                    with suppress(OSError):
                        _winapi.TerminateProcess(handle, 1)
                    if _winapi.WaitForSingleObject(handle, 1000) != _winapi.WAIT_OBJECT_0:
                        missed.append(pid)
            finally:
                _winapi.CloseHandle(handle)
        if wrapper is not None:
            if wrapper.returncode is None:
                with suppress(ProcessLookupError):
                    wrapper.kill()
            await asyncio.wait_for(wrapper.wait(), timeout=2)
        assert not missed, f'Could not clean up owned fake CLI descendants: {missed}'
