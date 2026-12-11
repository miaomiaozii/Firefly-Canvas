"""Manifest adapter for the #651 trusted-input journeys and the #694 screenshot smoke."""

from __future__ import annotations

from functools import partial
from importlib import import_module
import json
import os
from pathlib import Path
import shutil
import socket
import sys
import tempfile
import time

from websockets.exceptions import ConnectionClosed

from tools.composer_flow_evidence import validate_composer_flow_artifacts
from tools.edge_compatibility_evidence import validate_edge_compatibility_artifacts
from tools.generation_lifecycle_evidence import validate_generation_lifecycle_artifacts
from tools.global_settings_smoke_evidence import validate_global_settings_smoke_artifacts
from tools.native_browser_evidence import validate_native_browser_artifacts
from tools.project_linked_generation_evidence import validate_project_linked_generation_artifacts


# Composer shares one ASGI server, while lifecycle opens both servers per viewport.
MANIFEST_CASES = {
    "native-browser": ("core_surface_browser", "main", validate_native_browser_artifacts, (5, 5)),
    "project-linked-generation": (
        "project_linked_generation_native_browser", "linked_generation_main", validate_project_linked_generation_artifacts, (1, 1),
    ),
    "generation-lifecycle": (
        "generation_lifecycle_browser", "run_lifecycle_evidence", validate_generation_lifecycle_artifacts, (10, 10),
    ),
    "composer-flow": ("composer_flow_native_browser", "composer_flow_main", validate_composer_flow_artifacts, (1, 5)),
    "edge-compatibility": (
        "edge_compatibility_browser", "edge_compatibility_main", validate_edge_compatibility_artifacts, (1, 1),
    ),
    "global-settings-smoke": (
        "global_settings_smoke_browser", "global_settings_smoke_main", validate_global_settings_smoke_artifacts, (1, 1),
    ),
}
EDGE_ABSENT = "Microsoft Edge executable (msedge.exe) not found"


def assigned_manifest_ports(root: Path) -> dict[str, list[int]]:
    ports = {"asgi": [], "cdp": []}
    for path in sorted(root.glob("manifest-ports-*.log")):
        for line in path.read_text(encoding="ascii").splitlines():
            kind, port = line.split()
            ports[kind].append(int(port))
    return ports


def _remove_closed_manifest_profile(profile: Path) -> None:
    # Windows can defer release of the inherited stderr handle after Chromium exits.
    deadline = time.monotonic() + 3
    while profile.exists():
        assert not profile.is_symlink() and not profile.is_junction(), profile
        try:
            shutil.rmtree(profile)
            return
        except (PermissionError, FileNotFoundError):
            if not profile.exists():
                return
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.05)


def _install_manifest_browser_fence(root: Path, case: str) -> None:
    from tests import native_browser

    guard = sys.modules.get("sitecustomize")
    assert getattr(guard, "_GuardedPopen", None) is native_browser.subprocess.Popen
    assert getattr(guard, "_guarded_socket_connect", None) is socket.socket.connect
    assert getattr(guard, "_guarded_getaddrinfo", None) is socket.getaddrinfo
    temp = Path(tempfile.gettempdir()).resolve()
    assert temp == root / "temp"
    expect_edge = case == "edge-compatibility"
    launch = native_browser.browser_popen
    start = native_browser.NativeBrowser.launch
    close = native_browser.NativeBrowser.close
    profiles = set()

    def record(kind, port):
        assert 0 < port < 65536 and port != 3000, (kind, port)
        with (root / f"manifest-ports-{os.getpid()}.log").open("a", encoding="ascii") as log:
            print(kind, port, file=log)

    def deny_user_port(event, args):
        if event in {"socket.connect", "socket.sendto", "socket.bind"}:
            address = args[1]
            if isinstance(address, tuple) and len(address) >= 2 and address[1] == 3000:
                raise PermissionError("browser journeys may not use port 3000")

    def private_listen():
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            listener.bind(("127.0.0.1", 0))
            record("asgi", listener.getsockname()[1])
            listener.listen(2048)
            return listener
        except BaseException:
            listener.close()
            raise

    def launch_owned_browser(args, **kwargs):
        executable = Path(args[0]).resolve(strict=True)
        assert executable.name.lower() == ("msedge.exe" if expect_edge else "chrome.exe")
        assert os.path.normcase(str(executable)) in guard._browser_paths
        assert [arg for arg in args if arg.startswith("--headless")] == ["--headless=new"]
        assert [arg for arg in args if arg.startswith("--remote-debugging")] == [
            "--remote-debugging-address=127.0.0.1", "--remote-debugging-port=0",
        ]
        dirs = [Path(arg.split("=", 1)[1]) for arg in args if arg.startswith("--user-data-dir=")]
        assert len(dirs) == 1
        profile = dirs[0].resolve(strict=True)
        assert profile.parent == temp and profile not in profiles
        # NativeBrowser opens its own stderr file before calling Popen.
        assert {p.name for p in profile.iterdir()} == {"browser.stderr.log"}
        assert [arg for arg in args[1:] if not arg.startswith("--")] == ["about:blank"]
        profiles.add(profile)
        return launch([*args, "--force-webrtc-ip-handling-policy=disable_non_proxied_udp"], **kwargs)

    def start_owned_browser(cls, executable, **kwargs):
        browser = start(executable, **kwargs)
        try:
            port_file = browser.profile / "DevToolsActivePort"
            record("cdp", int(port_file.read_text(encoding="utf-8").splitlines()[0]))
        except BaseException:
            browser.close()
            raise
        return browser

    def close_owned_browser(browser):
        process = browser.process
        try:
            # #651: killing the browser root during concurrent exits can orphan a
            # Chrome utility. Ask Chromium to shut down its own descendants first.
            if process.poll() is None:
                try:
                    browser.cdp.command("Browser.close")
                except ConnectionClosed:
                    # Chromium may close the page socket before acknowledging.
                    pass
            assert process.wait(timeout=8) == 0, "owned browser did not shut down cleanly"
        finally:
            close(browser)
        profile = browser.profile
        assert profile in profiles and profile.parent == temp, profile
        _remove_closed_manifest_profile(profile)

    sys.addaudithook(deny_user_port)
    native_browser.bind_browser_loopback_socket = private_listen
    native_browser.browser_popen = launch_owned_browser
    native_browser.NativeBrowser.launch = classmethod(start_owned_browser)
    native_browser.NativeBrowser.close = close_owned_browser


def run_manifest_journey(case: str, root: Path) -> None:
    module_name, entry, validator, expected_port_counts = MANIFEST_CASES[case]
    _install_manifest_browser_fence(root, case)
    module = import_module(f"tests.{module_name}")
    if case == "native-browser":
        # Windows spawns fresh interpreters for the existing core-surface pool.
        module.ProcessPoolExecutor = partial(
            module.ProcessPoolExecutor, initializer=_install_manifest_browser_fence, initargs=(root, case),
        )
    artifacts = root / "artifacts"
    edge_available = case != "edge-compatibility" or module.find_edge_executable() is not None
    sys.argv = [str(module.__file__), "--artifacts-dir", str(artifacts)]
    exit_code = getattr(module, entry)()
    assert exit_code == 0, (case, exit_code)
    ports = assigned_manifest_ports(root)
    if not edge_available:
        manifest = json.loads((artifacts / "manifest.json").read_text(encoding="utf-8"))
        assert manifest["status"] == "skipped" and manifest["skip_reason"] == EDGE_ABSENT, manifest
        assert not any(ports.values()), ports
        receipt = {"status": "skipped", "skip_reason": EDGE_ABSENT}
    else:
        receipt = validator(artifacts)
        assert receipt["status"] in {"validated", "passed"}, receipt
        assert (len(ports["asgi"]), len(ports["cdp"])) == expected_port_counts, (case, ports)
    assert not list((root / "temp").glob("firefly-native-browser-profile-*"))
    (root / "manifest-receipt.json").write_text(json.dumps(receipt), encoding="utf-8")
