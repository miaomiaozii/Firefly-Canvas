"""Free-space checks and ownership of runner scratch directories (#746).

A run's ``work-*`` directory carries an owner record (PID, process creation
time, host). Startup cleanup treats a directory as abandoned only when that
owner provably ended, or, without a usable record, after a day without
changes. A live owner is never reclaimed, however old.
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import socket
import stat
import sys
import time
from pathlib import Path

if __package__:
    from firefly_json_io import write_json_atomic
else:
    # Same as tools/fullpytest_par.py: take the writer from this checkout without leaving it on
    # sys.path, where it would outrank the checkout a full run is testing.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    try:
        from firefly_json_io import write_json_atomic
    finally:
        sys.path.pop(0)

GIB = 2 ** 30
OWNER_FILE = 'fullpytest-owner.json'
UNOWNED_MAX_AGE = 24 * 3600.0
# tempfile.TemporaryDirectory(prefix='work-') appends 8 of [a-z0-9_]; anything else is not runner scratch.
WORK_DIR = re.compile(r'work-[a-z0-9_]{8}')

ALIVE, GONE, UNKNOWN = 'alive', 'gone', 'unknown'


def gib(size: float) -> str:
    return f'{size / GIB:.1f} GiB'


def _existing(path: Path) -> Path:
    path = Path(os.path.abspath(path))
    while not path.exists() and path.parent != path:
        path = path.parent
    return path


def volume_of(path: Path) -> str:
    path = _existing(path)
    if path.drive:
        return path.anchor
    while not os.path.ismount(path) and path.parent != path:
        path = path.parent
    return str(path)


def free_space_shortfalls(paths: dict[str, Path], required: int) -> list[dict]:
    """Every role whose volume has less than ``required`` bytes free (paths may not exist yet)."""
    shortfalls = []
    for role, path in paths.items():
        free = shutil.disk_usage(str(_existing(path))).free
        if free < required:
            shortfalls.append({'role': role, 'path': Path(path), 'volume': volume_of(path),
                               'free': free, 'required': required})
    return shortfalls


def _filetime_seconds(value: int) -> float:
    return (value - 116_444_736_000_000_000) / 10_000_000


def _windows_process(pid: int) -> tuple[str, float | None]:
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    kernel32.GetProcessTimes.argtypes = [ctypes.c_void_p, *([ctypes.POINTER(ctypes.c_uint64)] * 4)]
    kernel32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        # Only ERROR_INVALID_PARAMETER means "no such process"; access denied means it exists.
        return (GONE if ctypes.get_last_error() == 87 else UNKNOWN), None
    try:
        created, exited, kernel, user = (ctypes.c_uint64() for _ in range(4))
        code = ctypes.c_uint32()
        if not kernel32.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited),
                                        ctypes.byref(kernel), ctypes.byref(user)) or not created.value:
            return UNKNOWN, None
        if exited.value or (kernel32.GetExitCodeProcess(handle, ctypes.byref(code)) and code.value != 259):
            return GONE, None
        return ALIVE, _filetime_seconds(created.value)
    finally:
        kernel32.CloseHandle(handle)


def _posix_process(pid: int) -> tuple[str, float | None]:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return GONE, None
    except PermissionError:
        pass
    except OSError:
        return UNKNOWN, None
    try:
        fields = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
        boot = next(float(line.split()[1]) for line in Path('/proc/stat').read_text().splitlines()
                    if line.startswith('btime '))
        return ALIVE, boot + int(fields[19]) / os.sysconf('SC_CLK_TCK')
    except (OSError, ValueError, IndexError, StopIteration):
        return ALIVE, None


def process_identity(pid: int) -> tuple[str, float | None]:
    """``(state, creation epoch seconds)``; the creation time is ``None`` when unreadable."""
    if pid <= 0:
        return UNKNOWN, None
    try:
        return _windows_process(pid) if os.name == 'nt' else _posix_process(pid)
    except (OSError, AttributeError, OverflowError):
        return UNKNOWN, None


def claim_work_dir(path: Path, **details) -> None:
    _, started = process_identity(os.getpid())
    record = {'pid': os.getpid(), 'started': started, 'host': socket.gethostname(),
              'claimed': time.time(), **{key: str(value) for key, value in details.items()}}
    write_json_atomic(path / OWNER_FILE, record)


def owner_state(path: Path) -> tuple[str, str]:
    """Whether the run recorded in ``path`` still holds it: ``(state, explanation)``."""
    try:
        record = json.loads((path / OWNER_FILE).read_text(encoding='utf-8'))
    except FileNotFoundError:
        return UNKNOWN, 'no owner record'
    except (OSError, ValueError):
        return UNKNOWN, 'unreadable owner record'
    if not isinstance(record, dict) or type(record.get('pid')) is not int:
        return UNKNOWN, 'unreadable owner record'
    pid, started = record['pid'], record.get('started')
    if record.get('host') != socket.gethostname():
        return UNKNOWN, f'owner on another host ({record.get("host")})'
    state, current = process_identity(pid)
    if state == ALIVE and isinstance(started, (int, float)) and current is not None and abs(current - started) > 1.0:
        return GONE, f'owner pid {pid} was reused by a later process'
    if state == ALIVE:
        return ALIVE, f'owner pid {pid} is running'
    if state == GONE:
        return GONE, f'owner pid {pid} has exited'
    return UNKNOWN, f'owner pid {pid} cannot be inspected'


def last_change(path: Path) -> float:
    """Newest mtime of ``path`` and its direct entries (cheap, conservative activity signal)."""
    newest = path.lstat().st_mtime
    try:
        with os.scandir(path) as entries:
            for entry in entries:
                try:
                    newest = max(newest, entry.stat(follow_symlinks=False).st_mtime)
                except OSError:
                    continue
    except OSError:
        pass
    return newest


def abandoned(path: Path, now: float, max_age: float = UNOWNED_MAX_AGE) -> str | None:
    """Reason to reclaim a ``work-*`` directory, or ``None`` to keep it."""
    state, why = owner_state(path)
    if state == ALIVE:
        return None
    if state == GONE:
        return why
    idle = now - last_change(path)
    return f'{why}, unchanged for {idle / 3600:.1f} h' if idle > max_age else None


def interrupted_work_dirs(output_dir: Path, now: float | None = None) -> list[tuple[Path, str]]:
    """``<output-dir>/<label>/work-*`` left behind by runs that can no longer clean up."""
    now = time.time() if now is None else now
    found = []
    try:
        labels = sorted(output_dir.iterdir())
    except OSError:
        return []
    for label in labels:
        if not _plain_dir(label):
            continue
        try:
            children = sorted(label.iterdir())
        except OSError:
            continue
        for child in children:
            if WORK_DIR.fullmatch(child.name) and _plain_dir(child):
                reason = abandoned(child, now)
                if reason:
                    found.append((child, reason))
    return found


def _plain_dir(path: Path) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    junction = getattr(path, 'is_junction', lambda: False)()
    return stat.S_ISDIR(info.st_mode) and not junction


def tree_size(path: Path) -> int:
    total = 0
    stack = [path]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False) and not _entry_is_junction(entry):
                            stack.append(Path(entry.path))
                        else:
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def _entry_is_junction(entry: os.DirEntry) -> bool:
    return bool(getattr(entry, 'is_junction', lambda: False)())


def _retry_writable(function, path, *_):
    os.chmod(path, stat.S_IWRITE)
    function(path)


def remove_tree(path: Path) -> str | None:
    """Delete ``path`` (read-only files included); returns the error text on failure."""
    try:
        if sys.version_info >= (3, 12):
            shutil.rmtree(path, onexc=_retry_writable)
        else:
            shutil.rmtree(path, onerror=_retry_writable)
    except OSError as error:
        return str(error)
    return None
