import asyncio
import os
import sys
from contextlib import suppress
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services.cli_status import read_cli_status, run_cli_status_command
from tools.quality_gate import stop_process_id


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows CLI batch wrapper')
@pytest.mark.slow
def test_cli_status_timeout_reaps_cmd_grandchild(monkeypatch, tmp_path):
    import _winapi

    stub = Path(__file__).resolve().parent / 'stubs' / 'fake_pi_hang.cmd'
    companion = tmp_path / 'companion.pid'
    grandchild = tmp_path / 'grandchild.pid'
    monkeypatch.setenv('FAKE_PI_PIDFILE', str(companion))
    monkeypatch.setenv('FAKE_PI_GRANDCHILD_PIDFILE', str(grandchild))
    monkeypatch.setenv('FAKE_PI_GRANDCHILD', '1')
    monkeypatch.delenv('FAKE_PI_EXIT', raising=False)
    monkeypatch.setenv('PATH', str(Path(sys.executable).parent), prepend=os.pathsep)

    async def check():
        spawn = asyncio.create_subprocess_exec
        wrapper = None
        owned = {}

        async def start_stub(*args, **kwargs):
            nonlocal wrapper
            if args[0] != str(stub):
                return await spawn(*args, **kwargs)
            # The fake sidecar only spawns its grandchild after EOF.
            wrapper = await spawn(*args, stdin=asyncio.subprocess.DEVNULL, **kwargs)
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
                    return wrapper
                await asyncio.sleep(0.02)
            pytest.fail(f'Fake CLI did not start its process tree: {list(owned)}')

        monkeypatch.setattr(asyncio, 'create_subprocess_exec', start_stub)
        try:
            loop = asyncio.get_running_loop()
            with pytest.raises(TimeoutError):
                await run_cli_status_command(str(stub), timeout=0.1)
            # Windows can acknowledge termination before a descendant's handle signals.
            deadline = loop.time() + 1
            while True:
                surviving = {name: pid for name, (pid, handle) in owned.items()
                             if _winapi.WaitForSingleObject(handle, 0) != _winapi.WAIT_OBJECT_0}
                if not surviving or loop.time() >= deadline:
                    break
                await asyncio.sleep(0.02)
            assert not surviving, f'CLI wrapper exited with {wrapper.returncode}; descendants survived: {surviving}'
            assert wrapper.returncode is not None
        finally:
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

    asyncio.run(check())


def test_cli_status_probe_failure_warns_without_exception_diagnostics(caplog):
    app = SimpleNamespace(state=SimpleNamespace())
    diagnostic = 'private executable path from failed probe'

    async def probe():
        raise OSError(diagnostic)

    result = asyncio.run(read_cli_status(app, 'codex', probe))

    assert result == {'probe_status': 'error', 'message': 'CLI 状态检查失败。', 'last_checked': None}
    warnings = [record for record in caplog.records if record.name == 'app.services.cli_status']
    assert [record.levelname for record in warnings] == ['WARNING']
    assert diagnostic not in caplog.text
    assert warnings[0].exc_info is None
