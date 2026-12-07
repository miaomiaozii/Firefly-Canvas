"""Private restart handoff for a detached, explicitly restartable Windows service."""

import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

if sys.platform == "win32":
    import _winapi

_HELPER = Path(__file__).resolve()
_SCRIPT = _HELPER.with_name("restart-firefly.ps1")
_ROOT = _HELPER.parent.parent
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000  # Required by GetExitCodeProcess.


def _restart_powershell():
    exe = Path(os.environ.get("SystemRoot", "")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    if not exe.is_absolute() or not exe.is_file():
        raise FileNotFoundError("Windows PowerShell was not found at its system path.")
    return exe


def request_detached_restart(server, port):
    if sys.platform != "win32" or not server.started or server.should_exit:
        raise RuntimeError("The detached service is not ready for restart.")
    if type(port) is not int or not 1 <= port <= 65535:
        raise RuntimeError("Invalid detached service port.")
    _restart_powershell()
    if not _SCRIPT.is_file():
        raise FileNotFoundError(_SCRIPT)

    # Launch the helper directly, not through a venv redirector that starts another process.
    # The replacement still uses the original interpreter and its environment.
    python = sys.executable
    helper_python = sys._base_executable or python
    old = _winapi.OpenProcess(_winapi.SYNCHRONIZE | _PROCESS_QUERY_LIMITED_INFORMATION, True, os.getpid())
    try:
        startup = subprocess.STARTUPINFO(lpAttributeList={"handle_list": [old]})
        command = subprocess.list2cmdline([helper_python, "-I", "-S", str(_HELPER), str(old), str(port), python])
        # A job that prevents breakaway must fail before shutdown, not strand a killed helper.
        flags = _winapi.DETACHED_PROCESS | _winapi.CREATE_NEW_PROCESS_GROUP | _winapi.CREATE_BREAKAWAY_FROM_JOB
        helper, thread, _, _ = _winapi.CreateProcess(
            helper_python, command, None, None, True, flags, None, str(_ROOT), startup,
        )
        _winapi.CloseHandle(thread)
        _winapi.CloseHandle(helper)
    finally:
        _winapi.CloseHandle(old)
    server.should_exit = True


def _wait_then_restart(old, port, python):
    try:
        if _winapi.WaitForSingleObject(old, _winapi.INFINITE) != _winapi.WAIT_OBJECT_0:
            raise RuntimeError("Waiting for the original service failed.")
        code = _winapi.GetExitCodeProcess(old)
        if code != 0:
            raise RuntimeError(f"The original service exited with code {code}; not restarting.")
    finally:
        _winapi.CloseHandle(old)

    subprocess.run(
        [str(_restart_powershell()), "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-File", str(_SCRIPT), "-PythonPath", python, "-Port", str(port), "-StartOnly"],
        cwd=_ROOT, creationflags=subprocess.CREATE_NO_WINDOW, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace", check=True,
    )


def _log_helper_failure(exc):
    # Use the existing boot-log retention and runtime isolation; the old server log is closed now.
    runtime = Path(os.environ.get("FIREFLY_RUNTIME_ROOT", "").strip() or _ROOT)
    log_dir = runtime / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    with (log_dir / f"boot-{stamp}-{uuid4().hex}-restart.stderr.log").open("x", encoding="utf-8") as log:
        print(f"Restart helper: {exc}", file=log)
        if isinstance(exc, subprocess.CalledProcessError) and exc.output:
            print(exc.output, file=log)


if __name__ == "__main__":
    if sys.platform != "win32" or len(sys.argv) != 4:
        raise SystemExit(2)
    try:
        _wait_then_restart(int(sys.argv[1]), int(sys.argv[2]), sys.argv[3])
    except (OSError, RuntimeError, subprocess.CalledProcessError) as exc:
        _log_helper_failure(exc)
        raise SystemExit(1) from None
