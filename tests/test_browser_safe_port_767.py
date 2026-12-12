"""#767: the ports the browser journeys hand to Chrome stay in native_browser's Chrome-safe range.

This machine's dynamic port range starts at 1024, so bind(0) can return 6669, which Chrome refuses with
net::ERR_UNSAFE_PORT. Each test makes the first bind(0) land on such a port.
"""
import os
import socket
import sys
import tempfile
import types

import pytest

from tests import native_browser
from tests.browser_manifest_journeys import _install_manifest_browser_fence, assigned_manifest_ports

pytestmark = pytest.mark.skipif(os.name != "nt", reason="the journeys hold their ports with SO_EXCLUSIVEADDRUSE")

# 只用来造场景：本机 bind 0 实际分到过的 Chrome 受限端口；判定只看 BROWSER_PORT_RANGE。
RESTRICTED = (6669, 6668, 6667, 6666, 6665)


@pytest.fixture
def first_bind_zero_is_restricted(monkeypatch):
    real_bind = socket.socket.bind
    handed = []

    def bind(self, address):
        if address == ("127.0.0.1", 0) and not handed:
            for port in RESTRICTED:
                try:
                    real_bind(self, ("127.0.0.1", port))
                except OSError:
                    continue
                handed.append(port)
                return
            pytest.skip(f"every restricted port in {RESTRICTED} is taken on this machine")
        return real_bind(self, address)

    monkeypatch.setattr(socket.socket, "bind", bind)
    return handed


def held_for_chrome(sock):
    port = sock.getsockname()[1]
    return {
        "chrome_safe": port in native_browser.BROWSER_PORT_RANGE,
        "exclusive": sock.getsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE),
        "listening": sock.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN),
        "port": port,
    }


def test_the_manifest_asgi_listener_skips_a_restricted_port(tmp_path, monkeypatch, first_bind_zero_is_restricted):
    root = tmp_path.resolve()
    (root / "temp").mkdir()
    # The fence only installs under the gate's guard; stand in for it and undo every patch it makes.
    guard = types.SimpleNamespace(
        _GuardedPopen=native_browser.subprocess.Popen,
        _guarded_socket_connect=socket.socket.connect,
        _guarded_getaddrinfo=socket.getaddrinfo,
    )
    monkeypatch.setitem(sys.modules, "sitecustomize", guard)
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(root / "temp"))
    monkeypatch.setattr(sys, "addaudithook", lambda hook: None)
    for name in ("bind_browser_loopback_socket", "browser_popen"):
        monkeypatch.setattr(native_browser, name, getattr(native_browser, name))
    for name in ("launch", "close"):
        monkeypatch.setattr(native_browser.NativeBrowser, name, vars(native_browser.NativeBrowser)[name])

    _install_manifest_browser_fence(root, "generation-lifecycle")
    with native_browser.bind_browser_loopback_socket() as listener:
        held = held_for_chrome(listener)

    assert assigned_manifest_ports(root) == {"asgi": [held["port"]], "cdp": []}
    assert held == {"chrome_safe": True, "exclusive": 1, "listening": 1, "port": held["port"]}, held


def test_the_manifest_dead_proxy_skips_a_restricted_port(first_bind_zero_is_restricted):
    from tests.test_browser_runner_journeys import _dead_proxy_socket

    with _dead_proxy_socket("generation-lifecycle") as dead:
        held = held_for_chrome(dead)

    assert held == {"chrome_safe": True, "exclusive": 1, "listening": 0, "port": held["port"]}, held


def test_workers_start_their_port_search_at_different_points():
    # #770: a shared 49152 start let one worker re-bind the port another case had just released.
    starts = {next(native_browser.browser_port_candidates(pid)) for pid in range(1000, 1100)}
    assert len(starts) == 100
    candidates = list(native_browser.browser_port_candidates(4242))
    assert sorted(candidates) == list(native_browser.BROWSER_PORT_RANGE)
