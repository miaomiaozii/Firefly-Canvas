"""Exercise restart ownership and failure paths without launching either service."""
import os
import runpy
import subprocess
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
import uvicorn

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools"
WINDOWS = pytest.mark.skipif(sys.platform != "win32", reason="Windows restart launcher")


@pytest.mark.parametrize("stop,forced,shutdown_failed,lifespan_error", [
    (True, False, False, False),
    (False, False, False, False),
    (True, True, False, False),
    (True, False, True, False),
    (True, False, False, True),
])
def test_desktop_server_marks_clean_only_after_graceful_owner_stop(
    tmp_path, monkeypatch, stop, forced, shutdown_failed, lifespan_error,
):
    ready = tmp_path / "owned.boot.stdout.log.ready"
    marker = ready.with_name(ready.name + ".restart")
    other = tmp_path / "unowned.boot.stdout.log.ready.restart"
    other.write_text("leave alone", encoding="ascii")
    monkeypatch.setenv("FIREFLY_DESKTOP_READY_FILE", str(ready))
    server_cls = runpy.run_path(str(TOOLS / "desktop-server.py"))["DesktopServer"]
    server = server_cls(uvicorn.Config("unused"))
    with pytest.raises(RuntimeError):
        server.request_restart()
    server.started = True
    server.request_restart()
    assert marker.read_bytes() == b""
    assert not server.should_exit
    with pytest.raises(FileExistsError):
        server.request_restart()

    def finish(self, sockets=None):
        assert marker.read_bytes() == b""
        if stop:
            self._stop.set()
        self.force_exit = forced
        self.lifespan = SimpleNamespace(shutdown_failed=shutdown_failed, error_occurred=lifespan_error)

    with patch.object(uvicorn.Server, "run", finish), patch("threading.Thread"):
        server.run()
    clean = stop and not (forced or shutdown_failed or lifespan_error)
    assert marker.read_bytes() == (b"clean" if clean else b"")
    assert other.read_text(encoding="ascii") == "leave alone"


@WINDOWS
@pytest.mark.parametrize("start_error", [False, True])
def test_detached_request_only_exits_after_exact_handle_handoff(monkeypatch, start_error):
    import _winapi

    request = runpy.run_path(str(TOOLS / "restart-service.py"))["request_detached_restart"]
    monkeypatch.setitem(request.__globals__, "_restart_powershell", Mock())
    server = SimpleNamespace(started=True, should_exit=False)
    calls = Mock()
    calls.open.return_value = 72
    calls.create.return_value = (108, 112, 500, 501)

    def check_not_exiting(*args, **kwargs):
        assert not server.should_exit
        if start_error:
            raise PermissionError("job does not permit breakaway")
        return calls.create.return_value

    calls.create.side_effect = check_not_exiting
    with patch.multiple(_winapi, OpenProcess=calls.open, CreateProcess=calls.create, CloseHandle=calls.close):
        if start_error:
            with pytest.raises(PermissionError, match="breakaway"):
                request(server, 3248)
        else:
            request(server, 3248)
    calls.open.assert_called_once_with(_winapi.SYNCHRONIZE | 0x1000, True, os.getpid())
    exe, command, _, _, inherit, flags, env, cwd, startup = calls.create.call_args.args
    assert exe == (sys._base_executable or sys.executable)
    assert command == subprocess.list2cmdline([exe, "-I", "-S", str(TOOLS / "restart-service.py"),
                                               "72", "3248", sys.executable])
    assert inherit and env is None and cwd == str(ROOT)
    assert flags == _winapi.DETACHED_PROCESS | _winapi.CREATE_NEW_PROCESS_GROUP | _winapi.CREATE_BREAKAWAY_FROM_JOB
    assert startup.lpAttributeList == {"handle_list": [72]}
    assert [call.args for call in calls.close.call_args_list] == ([(72,)] if start_error else [(112,), (108,), (72,)])
    assert server.should_exit is not start_error


@WINDOWS
@pytest.mark.parametrize("wait_succeeds,exit_code", [(True, 0), (True, 1), (False, None)])
def test_detached_helper_starts_only_after_old_handle_exits_cleanly(monkeypatch, wait_succeeds, exit_code):
    import _winapi

    wait_then_restart = runpy.run_path(str(TOOLS / "restart-service.py"))["_wait_then_restart"]
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    monkeypatch.setitem(wait_then_restart.__globals__, "_restart_powershell", lambda: powershell)
    calls = Mock()
    calls.wait.return_value = _winapi.WAIT_OBJECT_0 if wait_succeeds else 258
    calls.get_code.return_value = exit_code
    with patch.multiple(_winapi, WaitForSingleObject=calls.wait, GetExitCodeProcess=calls.get_code,
                        CloseHandle=calls.close), patch.object(subprocess, "run", calls.launch):
        if wait_succeeds and exit_code == 0:
            wait_then_restart(72, 3248, sys.executable)
        else:
            with pytest.raises(RuntimeError):
                wait_then_restart(72, 3248, sys.executable)
    expected = ["wait"] + (["get_code"] if wait_succeeds else []) + ["close"]
    if wait_succeeds and exit_code == 0:
        expected += ["launch"]
        args, = calls.launch.call_args.args
        assert args[0] == str(powershell)
        assert args[args.index("-File") + 1:] == [str(TOOLS / "restart-firefly.ps1"),
                                                  "-PythonPath", sys.executable, "-Port", "3248", "-StartOnly"]
        assert calls.launch.call_args.kwargs["creationflags"] == subprocess.CREATE_NO_WINDOW
    assert [call[0] for call in calls.mock_calls] == expected
    calls.wait.assert_called_once_with(72, _winapi.INFINITE)
    calls.close.assert_called_once_with(72)


@WINDOWS
@pytest.mark.allow_child('powershell', reason='Exercise the Windows tray controller against owned fake process handles')
def test_tray_only_replaces_owned_child_after_actual_clean_exit(tmp_path):
    script = tmp_path / "verify-tray.ps1"
    script.write_text(textwrap.dedent(r"""
        $ErrorActionPreference = 'Stop'
        $tokens = $errors = $null
        $ast = [System.Management.Automation.Language.Parser]::ParseFile($env:TEST_SCRIPT, [ref]$tokens, [ref]$errors)
        if ($errors) { throw ($errors | Out-String) }
        foreach ($fn in $ast.FindAll({ param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] }, $false)) {
            . ([scriptblock]::Create($fn.Extent.Text))
        }
        function Start-FireflyDesktopService {
            $script:launches++
            $script:server = [pscustomobject]@{HasExited = $false}
            $script:deadline = [DateTime]::UtcNow.AddSeconds(60)
        }
        $activation = [pscustomobject]@{}
        $activation | Add-Member ScriptMethod WaitOne { return $false }
        $script:wantBrowser = $false
        $script:timer = [pscustomobject]@{}
        $script:timer | Add-Member ScriptMethod Stop {}
        $script:context = [pscustomobject]@{Exits = 0}
        $script:context | Add-Member ScriptMethod ExitThread { $this.Exits++ }
        $other = Join-Path $env:TEST_ROOT 'other.ready.restart'
        $otherExit = Join-Path $env:TEST_ROOT 'other.ready.exit'
        [IO.File]::WriteAllText($other, 'leave alone')
        [IO.File]::WriteAllText($otherExit, 'leave alone')
        foreach ($contents in @('', 'clean', 'already-exited', 'exit')) {
            $script:launches = 0
            $script:transition = ''
            $script:deadline = [DateTime]::UtcNow.AddSeconds(60)
            $script:readyPath = Join-Path $env:TEST_ROOT 'owned.ready'
            $script:restartPath = $script:readyPath + '.restart'
            $script:exitPath = $script:readyPath + '.exit'
            $old = [pscustomobject]@{HasExited = $false; Stops = 0; Disposed = $false}
            $old | Add-Member ScriptMethod RequestStop { $this.Stops++ }
            $old | Add-Member ScriptMethod Dispose { $this.Disposed = $true }
            $script:server = $old
            if ($contents -eq 'exit') {
                [IO.File]::WriteAllText($script:exitPath, '')
                Update-FireflyDesktop
                Update-FireflyDesktop
                if ($old.Stops -ne 1 -or $old.Disposed -or $script:transition -ne 'exit' -or
                        $null -ne $script:deadline -or $script:context.Exits) {
                    throw 'Exit marker must signal exactly one graceful stop with no force deadline'
                }
                $old.HasExited = $true
                Update-FireflyDesktop
                if (-not $old.Disposed -or $script:launches -or $script:context.Exits -ne 1 -or
                        (Test-Path $script:exitPath)) { throw 'Expected to exit only after owned child exits' }
                continue
            }
            if ($contents -eq 'already-exited') {
                [IO.File]::WriteAllText($script:restartPath, 'clean')
                $old.HasExited = $true
                Update-FireflyDesktop
                if (-not $old.Disposed -or $script:launches -ne 1) { throw 'missed the marker on an exited child' }
                continue
            }
            [IO.File]::WriteAllText($script:restartPath, '')
            Update-FireflyDesktop
            Update-FireflyDesktop
            if ($script:transition -ne 'restart' -or $null -ne $script:deadline -or $old.Stops -ne 1) {
                throw 'expected one graceful request without a force deadline'
            }
            [IO.File]::WriteAllText($script:restartPath, $contents)
            Update-FireflyDesktop
            if ($old.Disposed -or $script:launches) { throw 'replaced a running child' }
            $old.HasExited = $true
            if ($contents -eq 'clean') {
                Update-FireflyDesktop
                if (-not $old.Disposed -or $script:launches -ne 1 -or (Test-Path $script:restartPath)) {
                    throw 'expected exact marker cleanup and one replacement'
                }
            } else {
                $rejected = $false
                try { Update-FireflyDesktop } catch { $rejected = $true }
                if (-not $rejected -or $script:launches) { throw 'replaced a child that exited abnormally' }
                Stop-FireflyDesktopTree
            }
        }
        if ([IO.File]::ReadAllText($other) -cne 'leave alone' -or [IO.File]::ReadAllText($otherExit) -cne 'leave alone') {
            throw 'touched an unrelated marker'
        }
    """), encoding="utf-8-sig")
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    result = subprocess.run(
        [str(powershell), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
        cwd=tmp_path, env=dict(os.environ, TEST_ROOT=str(tmp_path), TEST_SCRIPT=str(TOOLS / "firefly-desktop.ps1")),
        capture_output=True, timeout=20,
    )
    assert result.returncode == 0, result.stderr or result.stdout
