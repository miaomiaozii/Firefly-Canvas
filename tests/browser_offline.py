"""Offline guard and fake pi host for the settings/Agent browser runners (#716, #737).

These runners load the real app in-process from whatever shell starts L1, and that shell may hold
real provider keys. go_offline() drops key-like variables before the app is imported, then refuses
every non-loopback socket or DNS lookup and every child process except the browser and taskkill.
The runner fails on whatever was refused instead of quietly sending a paid request.
"""
import asyncio
import ipaddress
import os
import re
import socket
import subprocess
import sys
import threading
from pathlib import Path

from tests.fake_agent_host import STUB_PI_CLI


SECRET_ENV = re.compile(r"KEY|TOKEN|SECRET|PASS|AUTH|CREDENTIAL|COOKIE|OPENAI|ANTHROPIC|GEMINI|GOOGLE|AZURE|AWS|DEEPSEEK|COMFLY|CODEX|^PI_|PROXY", re.I)


def scrub_secret_env() -> list[str]:
    dropped = sorted(name for name in os.environ if SECRET_ENV.search(name))
    for name in dropped:
        os.environ.pop(name, None)
    os.environ["NO_PROXY"] = "127.0.0.1,localhost"
    return dropped


def go_offline(browser: Path) -> "OfflineAudit":
    scrub_secret_env()
    return OfflineAudit(browser).install()


def _loopback(host) -> bool:
    if host is None:
        return True
    host = host.decode() if isinstance(host, bytes) else str(host)
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.split("%")[0]).is_loopback
    except ValueError:
        return False


class OfflineAudit:
    def __init__(self, browser: Path):
        self.browser = os.path.normcase(str(browser))
        self.refused: list[str] = []
        self.lock = threading.Lock()

    def _refuse(self, what: str):
        with self.lock:
            self.refused.append(what)
        raise PermissionError(f"offline browser runner refused {what}")

    def install(self):
        audit = self
        connect, connect_ex, getaddrinfo = socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo

        def address_host(address):
            return address[0] if isinstance(address, tuple) and address else None

        def guarded_connect(sock, address):
            if not _loopback(address_host(address)):
                audit._refuse(f"socket {address!r}")
            return connect(sock, address)

        def guarded_connect_ex(sock, address):
            if not _loopback(address_host(address)):
                audit._refuse(f"socket {address!r}")
            return connect_ex(sock, address)

        def guarded_getaddrinfo(host, *args, **kwargs):
            if not _loopback(host):
                audit._refuse(f"dns {host!r}")
            return getaddrinfo(host, *args, **kwargs)

        socket.socket.connect = guarded_connect
        socket.socket.connect_ex = guarded_connect_ex
        socket.getaddrinfo = guarded_getaddrinfo

        popen = subprocess.Popen

        class OfflineProcess(popen):
            def __init__(self, args, *rest, **kwargs):
                first = args if isinstance(args, (str, bytes, os.PathLike)) else args[0]
                name = os.path.normcase(os.fspath(first))
                if name != audit.browser and os.path.basename(name) not in ("taskkill.exe", "taskkill"):
                    audit._refuse(f"process {first!r}")
                super().__init__(args, *rest, **kwargs)

        subprocess.Popen = OfflineProcess

        async def refused_exec(program, *args, **kwargs):
            audit._refuse(f"async process {program!r}")

        asyncio.create_subprocess_exec = refused_exec
        asyncio.create_subprocess_shell = refused_exec
        return self


class FakeStdin:
    def __init__(self):
        self.lines: list[str] = []

    def write(self, data):
        self.lines.append(str(data))
        return len(data)

    def flush(self):
        return None

    def close(self):
        return None


class FakeProcess:
    """Stand-in for the `pi --mode rpc` subprocess: keeps the session running, emits nothing."""

    def __init__(self):
        self.stdin = FakeStdin()
        self.returncode = None

    def poll(self):
        return None

    def terminate(self):
        return None

    def kill(self):
        return None

    def wait(self, timeout=None):
        return None


def prepare_fake_pi_env(root: Path):
    """Call before loading the app: resolve_pi_cli prefers FIREFLY_PI_CLI, and /chat-models reads ~/.pi/agent."""
    os.environ["FIREFLY_PI_CLI"] = str(STUB_PI_CLI)
    pi_agent_dir = root / "pi-agent"
    pi_agent_dir.mkdir(parents=True, exist_ok=True)
    os.environ["FIREFLY_PI_AGENT_DIR"] = str(pi_agent_dir)


def install_fake_pi(session_prefix: str):
    """Swap spawning for an in-memory process; returns the manager and the list of spawned autonomy levels."""
    agent_host_module = sys.modules["app.services.agent_host"]
    agent_host_module.PI_CLI = str(STUB_PI_CLI)
    manager = agent_host_module.agent_host_manager
    spawned: list[str] = []

    async def fake_spawn(session, model="", autonomy="", continue_session=False):
        spawned.append(autonomy or session.autonomy)
        session.process = FakeProcess()
        session.status = "running"
        session.session_id = session.session_id or f"fake-session-{session_prefix}"
        session.session_file = session.session_file or "fake-session.jsonl"
        return True

    async def fake_fork_messages(session, timeout: float = 10.0):
        return []

    manager.spawn_session = fake_spawn
    manager.get_fork_messages = fake_fork_messages
    return manager, spawned
