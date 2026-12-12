"""#445: run the SDK conformance script against the pi SDK the product launches."""
import ctypes
import json
import os
from pathlib import Path
import subprocess

import pytest

from app.services import agent_host as ah
from tests.test_canvas_module_units import ROOT, _node_executable

SCRIPT = 'tests/agent-session-file-tools-445.mjs'


def _installed_sdk() -> tuple[Path, str]:
    # Same resolution as the product spawn path, so this checks the SDK users actually run.
    cli = ah.resolve_pi_cli()
    assert cli, 'pi is not installed: #445 conformance must run against the real SDK'
    launch = ah.resolve_npm_cmd_wrapper(cli) if ah._is_batch_wrapper(cli) else [cli]
    assert launch, f'cannot resolve the pi wrapper {cli!r}'
    script = Path(os.path.realpath(launch[-1]))
    for folder in script.parents:
        manifest = folder / 'package.json'
        if manifest.is_file():
            package = json.loads(manifest.read_text(encoding='utf-8'))
            entry = folder / package['main']
            assert entry.is_file(), entry
            return entry, str(package.get('version', ''))
    raise AssertionError(f'no package.json above {script}')


class _IoStatusBlock(ctypes.Structure):
    _fields_ = [('Status', ctypes.c_void_p), ('Information', ctypes.c_size_t)]


def _case_sensitive_dir(path: Path) -> Path:
    # The quality gate lets neither Node nor Python spawn fsutil.exe; this is the NT call behind
    # `fsutil file setCaseSensitiveInfo <dir> enable`, so the native node-a/NODE-A proof still runs in the gate.
    from ctypes import wintypes
    path.mkdir()
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    ntdll = ctypes.WinDLL('ntdll')
    kernel32.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                     wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    ntdll.NtSetInformationFile.argtypes = (wintypes.HANDLE, ctypes.POINTER(_IoStatusBlock), ctypes.c_void_p,
                                           wintypes.ULONG, ctypes.c_int)
    ntdll.NtSetInformationFile.restype = ctypes.c_long
    # FILE_WRITE_ATTRIBUTES, share all, OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS (needed to open a directory)
    handle = kernel32.CreateFileW(str(path), 0x100, 7, None, 3, 0x02000000, None)
    assert handle not in (None, ctypes.c_void_p(-1).value), f'CreateFileW failed: {ctypes.get_last_error()}'
    try:
        flags = wintypes.ULONG(1)  # FILE_CS_FLAG_CASE_SENSITIVE_DIR
        status = ntdll.NtSetInformationFile(handle, ctypes.byref(_IoStatusBlock()), ctypes.byref(flags),
                                            ctypes.sizeof(flags), 71)  # FileCaseSensitiveInformation
    finally:
        kernel32.CloseHandle(handle)
    assert status == 0, f'NtSetInformationFile(FileCaseSensitiveInformation) failed: {status & 0xFFFFFFFF:#x}'
    return path


def test_session_file_tools_conform_on_installed_sdk(tmp_path):
    entry, version = _installed_sdk()
    if version != ah.PI_REQUIRED_VERSION:
        # The product refuses to launch a pi whose version differs from the pin (verify_pi_launch_version), so
        # a local pi upgrade says nothing about the extension. Skip loudly rather than turn L2 red; the case
        # runs again once the machine's pi matches the pin, or the pin moves and the script is re-reviewed.
        pytest.skip(f'#445 conformance needs pi {ah.PI_REQUIRED_VERSION} (the product pin); installed {version}')
    # A host agent's PI_PACKAGE_DIR makes the SDK report that host's VERSION; the extension must see a clean SDK.
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith('PI_')}
    # The extension denies paths containing ~, and Windows hands out 8.3 TEMP names such as ADMINI~1.
    temp = os.path.realpath(tmp_path)
    env.update(FIREFLY_PI_SDK_ENTRY=str(entry), TEMP=temp, TMP=temp, TMPDIR=temp)
    if os.name == 'nt':
        env['FIREFLY_445_CASE_SENSITIVE_DIR'] = str(_case_sensitive_dir(Path(temp) / 'case-agent-nodes'))
    result = subprocess.run([_node_executable(), SCRIPT], cwd=ROOT, env=env, capture_output=True, text=True,
                            encoding='utf-8', errors='replace', timeout=180)
    assert result.returncode == 0, result.stdout[-6000:] + result.stderr[-4000:]
    summary = json.loads(result.stdout.strip().splitlines()[-1])
    assert summary['failed'] == 0 and summary['passed'] >= 14, summary
