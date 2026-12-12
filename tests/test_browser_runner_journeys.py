"""Run the retained legacy journeys in an isolated child (#655)."""

from __future__ import annotations

import ctypes
import errno
import http.server
import json
import os
from pathlib import Path
import re
import runpy
import socket
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit

import pytest

from tests.browser_manifest_journeys import (
    EDGE_ABSENT, MANIFEST_CASES, assigned_manifest_ports, run_manifest_journey,
)
from tools import quality_gate
from tools.process_tree import ProcessJob, _process_lifetime, process_parent_map


ROOT = Path(__file__).resolve().parents[1]
PORTS = range(3350, 3400)
CASES = {
    "excel-import": ("excel_import_browser.py", 1, False),
    "canvas-boundaries": ("canvas_boundaries_browser.py", 1, False),
    "canvas-project-gone": ("canvas_project_gone_browser.py", 1, True),
    "ws-stats-reconnect": ("ws_stats_reconnect_browser.py", 1, True),
    "video-failure": ("video_failure_browser.py", 1, False),
    "node-flow-cascade": ("node_flow_browser.py", 1, False),
    "browser-tracer": ("conversation_browser.py", 2, False),
}
_GATE_PROXY = "FIREFLY_QUALITY_GATE_BROWSER_PROXY"


def _gate_guard():
    guard = sys.modules.get("sitecustomize")
    if guard is not None and all(
        getattr(guard, name, None) is hook
        for name, hook in (
            ("_GuardedPopen", subprocess.Popen),
            ("_guarded_socket_connect", socket.socket.connect),
            ("_guarded_getaddrinfo", socket.getaddrinfo),
        )
    ):
        return guard
    return None


def _case_ports(case):
    offset = tuple(CASES).index(case) * 7
    return PORTS[offset:offset + 7]


def _exclusive_port(bind, candidates):
    for port in candidates:
        try:
            bind(("127.0.0.1", port))
            return port
        except OSError as exc:
            if exc.errno not in {errno.EADDRINUSE, errno.EACCES, 10048, 10013}:
                raise
    raise RuntimeError(f"no private loopback port available in {candidates}")


class _UnicodeString(ctypes.Structure):
    _fields_ = [("length", ctypes.c_ushort), ("capacity", ctypes.c_ushort), ("buffer", ctypes.c_void_p)]


class _RunnerProcessAudit:
    def __init__(self, runner, root):
        # Native inspection works under the inherited spawn guard without a
        # second executable or an optional dependency.
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.kernel.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        self.kernel.OpenProcess.restype = ctypes.c_void_p
        self.kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        self.kernel.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        self.query = ctypes.WinDLL("ntdll").NtQueryInformationProcess
        self.query.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32,
                               ctypes.POINTER(ctypes.c_uint32)]
        self.query.restype = ctypes.c_uint32
        self.marker = re.compile(re.escape(os.path.normcase(str(root))) + r'(?=[\\"\s]|$)')
        self.runner = runner
        # Retain identities across polls, including exited intermediates. A
        # stored parent PID alone is not proof of ownership after it exits.
        self.handles = {runner.pid: int(runner._handle)}
        self.commands = {}

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        for pid, handle in self.handles.items():
            if pid != self.runner.pid:
                self.kernel.CloseHandle(handle)

    def _command(self, handle):
        missing = {0xC0000022, 0xC000010A, 0xC000000B, 0xC0000225}
        size = ctypes.c_uint32()
        status = self.query(handle, 60, None, 0, ctypes.byref(size))  # ProcessCommandLineInformation
        if status in missing:
            return ""
        assert status == 0xC0000004 and size.value >= ctypes.sizeof(_UnicodeString), hex(status)
        buffer = ctypes.create_string_buffer(size.value)
        status = self.query(handle, 60, buffer, len(buffer), None)
        if status in missing:
            return ""
        assert status == 0, hex(status)
        command = _UnicodeString.from_buffer(buffer)
        if not command.length:
            return ""
        start = ctypes.addressof(buffer)
        assert start <= command.buffer <= start + len(buffer) - command.length
        return ctypes.wstring_at(command.buffer, command.length // ctypes.sizeof(ctypes.c_wchar))

    def _open(self, pid):
        handle = self.kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            assert ctypes.get_last_error() in (5, 87), f"could not open process {pid} for cleanup audit"
        return handle

    def _observe(self, *, scan_paths=False):
        parents = process_parent_map()
        assert os.getpid() in parents, "could not enumerate processes for browser cleanup"
        candidates = parents.keys() - {0, 4, os.getpid()}
        children = {}
        for pid in candidates:
            children.setdefault(parents[pid], []).append(pid)

        if scan_paths:
            for pid in sorted(candidates - self.handles.keys()):
                handle = self._open(pid)
                if not handle:
                    continue
                try:
                    line = self._command(handle)
                    if self.marker.search(os.path.normcase(line)):
                        self.commands[pid] = line
                        self.handles[pid], handle = handle, None
                finally:
                    if handle:
                        self.kernel.CloseHandle(handle)

        pending = list(self.handles)
        while pending:
            parent = pending.pop()
            if parent not in children:
                continue
            started, exited = _process_lifetime(self.handles[parent])
            assert started is not None, f"could not establish lifetime of owned process {parent}"
            for pid in children[parent]:
                if pid in self.handles:
                    continue
                handle = self._open(pid)
                if not handle:
                    continue
                try:
                    born, _ = _process_lifetime(handle)
                    # An orphan can carry a ppid from an earlier use of this
                    # number. Only admit births within this owned lifetime.
                    if born is not None and started <= born and (exited is None or born <= exited):
                        self.commands[pid] = self._command(handle)
                        self.handles[pid], handle = handle, None
                        pending.append(pid)
                finally:
                    if handle:
                        self.kernel.CloseHandle(handle)

        if scan_paths:
            return {pid: self.commands[pid] or self._command(handle) or "<unavailable>"
                    for pid, handle in self.handles.items()
                    if pid != self.runner.pid and _process_lifetime(handle)[1] is None}

    def wait(self, timeout):
        deadline = time.monotonic() + timeout
        while True:
            self._observe()
            remaining = deadline - time.monotonic()
            try:
                self.runner.wait(timeout=max(0, min(0.3, remaining)))
                return
            except subprocess.TimeoutExpired:
                if remaining <= 0:
                    raise

    def finish(self):
        if self.runner.poll() is None:
            self.runner.kill()
            self.runner.wait(timeout=5)
        start = time.monotonic()
        live = self._observe(scan_paths=True)
        seen = set(live)
        while live and (remaining := start + 10 - time.monotonic()) > 0:
            time.sleep(min(0.1, remaining))
            live = self._observe(scan_paths=True)
            seen.update(live)
        waited = round(time.monotonic() - start, 3)

        forced, attempted = {}, set()
        final = live
        deadline = time.monotonic() + 2
        while final:
            for pid in final.keys() - attempted:
                attempted.add(pid)
                # The retained query handle pins this PID; terminate only the
                # verified object, not a tree expanded from possibly stale PIDs.
                handle = self.kernel.OpenProcess(0x0001, False, pid)  # PROCESS_TERMINATE
                if handle:
                    try:
                        if self.kernel.TerminateProcess(handle, 1):
                            forced[pid] = final[pid]
                    finally:
                        self.kernel.CloseHandle(handle)
            final = self._observe(scan_paths=True)
            if not final or time.monotonic() >= deadline:
                break
            time.sleep(0.05)
        final = self._observe(scan_paths=True)
        return {
            "wait_seconds": waited,
            "self_exited_count": len(seen - live.keys()),
            "ended_count": len(forced.keys() - final.keys()),
            "forced_processes": self._details(forced),
            "processes_after_reap": self._details(final),
        }

    @staticmethod
    def _details(processes):
        return [{"pid": pid, "command_line": line} for pid, line in sorted(processes.items())]


def _busy_ports(ports):
    deadline = time.monotonic() + 5
    pending = set(ports)
    while pending:
        for port in sorted(pending):
            with socket.socket() as probe:
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                try:
                    probe.bind(("127.0.0.1", port))
                except OSError as exc:
                    if exc.errno not in {errno.EADDRINUSE, errno.EACCES, 10048, 10013}:
                        raise
                else:
                    pending.remove(port)
        if not pending or time.monotonic() >= deadline:
            break
        time.sleep(0.1)
    return sorted(pending)


def _dead_proxy_socket(case):
    # The caller holds this non-listening socket exclusively until the runner
    # and any native descendants have been checked and reaped.
    if case in MANIFEST_CASES:
        # Chrome refuses a restricted proxy port with an error of its own, and the
        # case would no longer test an unreachable proxy (#767).
        from tests.native_browser import bind_browser_loopback_socket

        return bind_browser_loopback_socket(exclusive=True, listen=False)
    dead_socket = socket.socket()
    try:
        dead_socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        _exclusive_port(dead_socket.bind, _case_ports(case))
    except BaseException:
        dead_socket.close()
        raise
    return dead_socket


def _private_child_environment(root, dead_proxy, inherited_guard):
    if inherited_guard is None:
        env = quality_gate.isolated_environment(root, ROOT, dead_proxy)
        env.pop("FIREFLY_QUALITY_GATE_BROWSER_USERPROFILE", None)
    else:
        # The outer gate owns this site's proxy and guard paths. Its Popen will
        # forward those itself; passing another sitecustomize would just conflict.
        env = {
            key: value for key, value in os.environ.items()
            if key.upper() in quality_gate.PASSTHROUGH_ENV_NAMES
        }
        env.update(quality_gate.writable_runtime_roots(root))
    env.update(PYTHONIOENCODING="utf-8", TMPDIR=env["TEMP"])
    return env


@pytest.mark.slow
@pytest.mark.parametrize("case", (*CASES, *MANIFEST_CASES))
def test_browser_runner_journey(case, tmp_path):
    if os.name != "nt":
        pytest.skip("the existing runners require installed Windows Chrome or Edge")

    inherited_guard = _gate_guard()
    assert not os.environ.get("FIREFLY_QUALITY_GATE") or inherited_guard is not None, (
        "run the browser lane separately from an incompatible pytest process guard"
    )
    proxy_port = None
    cleanup = {}
    stdout_path, stderr_path = tmp_path / "stdout.log", tmp_path / "stderr.log"
    try:
        with _dead_proxy_socket(case) if inherited_guard is None else socket.socket() as dead_socket:
            dead_proxy = ""
            if inherited_guard is None:
                proxy_port = dead_socket.getsockname()[1]
                dead_proxy = f"http://127.0.0.1:{proxy_port}"
            env = _private_child_environment(tmp_path, dead_proxy, inherited_guard)
            with ProcessJob() as job, stdout_path.open("wb") as stdout, stderr_path.open("wb") as stderr:
                # Resolve the checkout from cwd; the full runner exports only its guard in PYTHONPATH.
                process = job.spawn(
                    [sys.executable, "-B", "-m", "tests.test_browser_runner_journeys", case, str(tmp_path)],
                    cwd=ROOT, env=env, stdin=subprocess.PIPE, stdout=stdout, stderr=stderr,
                    encoding="utf-8", creationflags=subprocess.CREATE_NO_WINDOW,
                )
                with _RunnerProcessAudit(process, tmp_path) as audit:
                    try:
                        print(job.status(), flush=True)
                        with process.stdin:
                            print("start", file=process.stdin, flush=True)
                        audit.wait(timeout=360)
                    finally:
                        cleanup.update(audit.finish())
    finally:
        port_log = tmp_path / "ports.log"
        ports = {int(port) for port in port_log.read_text().splitlines()} if port_log.exists() else set()
        if case in MANIFEST_CASES:
            assigned = assigned_manifest_ports(tmp_path)
            cleanup.update(assigned_ports=assigned)
            ports.update(port for values in assigned.values() for port in values)
        if proxy_port is not None:
            ports.add(proxy_port)
        busy = _busy_ports(ports)
        cleanup.update(ports_checked=sorted(ports), ports_still_bound=busy)
        (tmp_path / "cleanup.json").write_text(json.dumps(cleanup), encoding="utf-8")
        print(f"{case} cleanup: {json.dumps(cleanup)}", flush=True)
        assert not (cleanup.get("processes_after_reap") or busy), cleanup
        if case in MANIFEST_CASES:
            assert not cleanup.get("forced_processes"), cleanup
        if inherited_guard is None:
            events = quality_gate.read_guard_events(tmp_path / "guard-events.jsonl", [])
            assert not quality_gate.blocking_guard_events(events), events

    stdout = stdout_path.read_text(encoding="utf-8", errors="replace")
    stderr = stderr_path.read_text(encoding="utf-8", errors="replace")
    assert process.returncode == 0, f"{stdout[-8000:]}\n{stderr[-8000:]}"
    if case in MANIFEST_CASES:
        receipt = json.loads((tmp_path / "manifest-receipt.json").read_text(encoding="utf-8"))
        if case == "edge-compatibility" and receipt == {"status": "skipped", "skip_reason": EDGE_ABSENT}:
            pytest.skip(receipt["skip_reason"])
        assert receipt["status"] in {"validated", "passed"}, receipt
        print(f"{case}: {json.dumps(receipt)}")
        return
    reports = json.loads((tmp_path / "browser-assertions.json").read_text(encoding="utf-8"))
    assert len(reports) == CASES[case][1]
    assert all(report["assertions"] > 0 and report["port"] in ports for report in reports)
    print(f"{case}: {json.dumps(reports)}")


def _run_guarded(case, root):
    assert sys.stdin.readline() == "start\n", "runner was not released by its supervising pytest process"
    guard = _gate_guard()
    assert guard is not None, "the gate's Python/Chrome guard was not loaded"
    proxy = urlsplit(os.environ[_GATE_PROXY])
    assert proxy.scheme == "http" and proxy.hostname == "127.0.0.1" and proxy.port not in (None, 3000)

    # Set the narrower writable roots before any production imports, including under fast's inherited guard.
    roots = quality_gate.writable_runtime_roots(root)
    os.environ.update(roots)
    os.environ.update(TMPDIR=roots["TEMP"], FIREFLY_TEST_MODE="1", FIREFLY_TEST_DISABLE_CLI_PROBES="1")
    temp = Path(tempfile.gettempdir()).resolve()
    assert temp == root / "temp"

    def deny_user_port(event, args):
        if event in {"socket.connect", "socket.sendto", "socket.bind"}:
            address = args[1]
            if isinstance(address, tuple) and len(address) >= 2 and address[1] == 3000:
                raise PermissionError("browser journeys may not use port 3000")

    if case in MANIFEST_CASES:
        run_manifest_journey(case, root)
        return

    sys.addaudithook(deny_user_port)
    from tests import conversation_browser as harness
    from tools import browser_process

    browser = harness.find_browser().resolve()
    assert browser.name.lower() == "chrome.exe", "only the existing headless Chrome runners are permitted"
    assert os.path.normcase(str(browser)) in guard._browser_paths, "Chrome must get the gate's proxy flags"

    launch = browser_process.browser_popen
    ports = set()
    profiles = set()

    def launch_owned_chrome(args, **kwargs):
        assert Path(args[0]).resolve() == browser
        assert [arg for arg in args if arg.startswith("--headless")] == ["--headless=new"]
        assert not any(arg.startswith("--remote-debugging") for arg in args)
        dirs = [Path(arg.split("=", 1)[1]) for arg in args if arg.startswith("--user-data-dir=")]
        assert len(dirs) == 1
        profile = dirs[0].resolve(strict=True)
        assert profile.parent == temp and profile not in profiles and not any(profile.iterdir())
        urls = [urlsplit(arg) for arg in args[1:] if not arg.startswith("--")]
        assert len(urls) == 1
        assert (urls[0].scheme, urls[0].hostname, urls[0].path) == (
            "http", "127.0.0.1", "/static/smart-canvas.html"
        )
        assert urls[0].port in ports
        profiles.add(profile)
        print(f"Chrome headless profile={profile} port={urls[0].port} proxy={proxy.port}", flush=True)
        return launch([*args, "--force-webrtc-ip-handling-policy=disable_non_proxied_udp"], **kwargs)

    reports = []

    def checked_assertions(result):
        assertions = result.get("assertions")
        assert isinstance(assertions, list) and assertions, result
        assert result.get("pass", result.get("ok")) is True and not result.get("errors"), result
        assert all(item.get("pass", item.get("ok")) is True for item in assertions), result
        return len(assertions)

    class PrivateServer(harness.ConversationBrowserServer):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            ports.add(self.httpd.server_port)

        def close(self):
            try:
                super().close()
            finally:
                ports.discard(self.httpd.server_port)

        def wait_for_result(self, start_count, timeout=60):
            result = super().wait_for_result(start_count, timeout=timeout)
            assertion_count = checked_assertions(result)
            if case == "canvas-boundaries":
                # The original runner returns the first report and would kill
                # Chrome before the existing client's reload assertions finish.
                assert result.get("session") == "before-reload", result
                after = super().wait_for_result(start_count + 1, timeout=timeout)
                assert after.get("session") == "after-reload", after
                assertion_count += checked_assertions(after)
            reports.append({"port": self.httpd.server_port, "assertions": assertion_count})
            return result

    class PrivateHTTPServer(harness.QuietThreadingHTTPServer):
        allow_reuse_address = False

        def server_bind(self):
            assert self.server_address == ("127.0.0.1", 0)
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            server_bind = super().server_bind

            def bind(address):
                self.server_address = address
                server_bind()

            port = _exclusive_port(bind, _case_ports(case))
            with (root / "ports.log").open("a", encoding="ascii") as log:
                print(port, file=log)

    http.server.ThreadingHTTPServer = harness.QuietThreadingHTTPServer = PrivateHTTPServer
    harness.ConversationBrowserServer = PrivateServer
    harness.browser_popen = browser_process.browser_popen = launch_owned_chrome
    # Excel imports the same harness by its legacy top-level name.
    sys.modules["conversation_browser"] = harness
    sys.path.insert(0, str(ROOT / "tests"))
    script, runs, artifact_args = CASES[case]
    runner = ROOT / "tests" / script
    sys.argv = [str(runner)]
    if artifact_args:
        sys.argv += ["--artifacts-dir", str(root / "artifacts"), "--shots-dir", str(root / "shots")]
    try:
        if runner == Path(harness.__file__).resolve():
            # Running the harness as __main__ would redefine the wrapped server.
            raise SystemExit(harness.main())
        runpy.run_path(str(runner), run_name="__main__")
    except SystemExit as exc:
        if exc.code != 0:
            raise
    assert len(profiles) == len(reports) == runs, reports
    assert not ports and not any(profile.exists() for profile in profiles), profiles
    (root / "browser-assertions.json").write_text(json.dumps(reports), encoding="utf-8")


if __name__ == "__main__":
    _run_guarded(sys.argv[1], Path(sys.argv[2]).resolve())
