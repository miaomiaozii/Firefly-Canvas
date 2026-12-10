import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]


class WindowsLauncherTests(unittest.TestCase):
    def test_launcher_python_can_import_project_modules_from_run_bat_working_directory(self):
        bundled_python = ROOT / "python" / "python.exe"
        launcher_python = bundled_python if bundled_python.exists() else Path(sys.executable)
        result = subprocess.run(
            [
                str(launcher_python),
                "-c",
                "import os,runpy,sys; sys.path.insert(0, os.path.dirname(os.path.abspath('main.py'))); import firefly_projects; print(firefly_projects.__file__)",
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertTrue(result.stdout.strip().endswith("firefly_projects.py"), result.stdout)

    def test_run_bat_waits_for_health_before_opening_browser(self):
        launcher = (ROOT / "run.bat").read_text(encoding="utf-8")
        helper = (ROOT / "tools" / "wait-for-local-server.ps1").read_text(encoding="utf-8")
        self.assertIn("launch-firefly.ps1", launcher)
        detached = (ROOT / "tools" / "launch-firefly.ps1").read_text(encoding="utf-8")
        self.assertIn("Start-Process", detached)
        self.assertIn("WindowStyle Hidden", detached)
        # The in-page restart button only appears for a --restartable service.
        self.assertIn("@('tools\\run-server.py', '--restartable')", detached)
        self.assertIn("runpy.run_path('main.py', run_name='__main__')", detached)
        self.assertIn("wait-for-local-server.ps1", detached)
        self.assertIn("Invoke-WebRequest", helper)
        self.assertIn("Start-Process $uri", helper)


@unittest.skipUnless(sys.platform == "win32", "Windows restart tool")
class RestartEnvironmentTests(unittest.TestCase):
    @pytest.mark.allow_child('powershell', reason='Run the copied restart script with mocked process operations and a temporary boot log')
    def test_development_restart_excludes_only_the_harness_variables_from_server(self):
        injected = {
            key: f"fixture-{key}"
            for key in (
                "PI_PACKAGE_DIR", "PI_CODING_AGENT_DIR", "PI_SESSION_FILE", "PI_SESSION_ID",
                "PI_PROVIDER", "PI_MODEL", "PI_REASONING_LEVEL", "BILLION_CONTEXT_NATIVE",
                "BILLION_CONTEXT_PROXY",
            )
        }
        preserved = {"FIREFLY_PI_CLI": "fixture-cli", "PI_OFFLINE": "1", "BILLION_CONTEXT_OTHER": "keep"}
        with tempfile.TemporaryDirectory(prefix="firefly-restart-env-") as directory:
            root = Path(directory)
            tools = root / "tools"
            tools.mkdir()
            for name in ("restart-firefly.ps1", "firefly-boot-logs.ps1"):
                shutil.copyfile(ROOT / "tools" / name, tools / name)
            names = ', '.join(f"'{name}'" for name in injected | preserved)
            (root / "check.ps1").write_text(
                "param([string]$PythonPath)\n"
                "$ErrorActionPreference = 'Stop'\n"
                "function Get-NetTCPConnection { [CmdletBinding()] param($LocalPort, $State) }\n"
                "function Get-CimInstance { [CmdletBinding()] param($ClassName, $Filter) }\n"
                "function Stop-Process { throw 'test must not stop a process' }\n"
                "$launches = [System.Collections.Generic.List[string]]::new()\n"
                "function Start-Process {\n"
                "  param($FilePath, $ArgumentList, $WorkingDirectory, $WindowStyle,\n"
                "        $RedirectStandardOutput, $RedirectStandardError)\n"
                "  $launches.Add(($ArgumentList -join ' '))\n"
                "  if (-not $RedirectStandardOutput) { return }\n"
                "  $snapshot = @{}\n"
                f"  foreach ($name in @({names})) {{\n"
                "    $value = [Environment]::GetEnvironmentVariable($name)\n"
                "    if ($null -ne $value) { $snapshot[$name] = $value }\n"
                "  }\n"
                "  $snapshot | ConvertTo-Json -Compress | Set-Content -LiteralPath $RedirectStandardOutput -Encoding ASCII\n"
                "}\n"
                "& (Join-Path $PSScriptRoot 'tools/restart-firefly.ps1') -PythonPath $PythonPath\n"
                "if ($launches.Count -ne 2 -or $launches[0] -cne 'tools\\run-server.py --restartable' -or\n"
                "    $launches[1] -notlike '*-File tools\\wait-for-local-server.ps1') { throw 'unexpected launch commands' }\n"
                + "\n".join(f"if ($env:{key} -cne '{value}') {{ throw 'parent {key} changed' }}"
                            for key, value in (injected | preserved).items()),
                encoding="utf-8",
            )
            result = subprocess.run(
                ["powershell.exe", "-NoLogo", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                 str(root / "check.ps1"), "-PythonPath", sys.executable],
                cwd=root, env={**os.environ, **injected, **preserved, "FIREFLY_RUNTIME_ROOT": str(root),
                               "FIREFLY_PORT": "3000"},
                capture_output=True, timeout=20,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            stdout, = (root / "logs").glob("boot-*.stdout.log")
            self.assertEqual(json.loads(stdout.read_text(encoding="utf-8")), preserved)

    @pytest.mark.allow_child('powershell', reason='Run the restart parameter fixture with mocked process operations and a temporary runtime')
    def test_start_only_passes_port_and_environment_without_touching_other_processes(self):
        with tempfile.TemporaryDirectory(prefix="firefly-start-only-") as directory:
            root = Path(directory)
            script = root / "check.ps1"
            script.write_text(
                "$ErrorActionPreference = 'Stop'\n"
                "function Get-NetTCPConnection { throw 'must not enumerate ports' }\n"
                "function Get-CimInstance { throw 'must not enumerate processes' }\n"
                "function Stop-Process { throw 'must not stop a process' }\n"
                "function Start-Process {\n"
                "  param($FilePath, $ArgumentList, $WorkingDirectory, $WindowStyle,\n"
                "        $RedirectStandardOutput, $RedirectStandardError)\n"
                "  if ($FilePath -ne $env:TEST_PYTHON) { throw 'wrong Python or unexpected browser helper' }\n"
                "  if (($ArgumentList -join ' ') -cne 'tools\\run-server.py --restartable') { throw 'wrong launch arguments' }\n"
                "  if ($WindowStyle -ne 'Hidden') { throw 'expected hidden launch' }\n"
                "  if ($env:FIREFLY_PORT -ne '3249' -or $env:FIREFLY_TEST_MARKER -ne 'preserved') { throw 'wrong env' }\n"
                "  if ($env:PI_PROVIDER) { throw 'harness env leaked' }\n"
                "  $launches.Add($FilePath)\n"
                "}\n"
                "$launches = [System.Collections.Generic.List[string]]::new()\n"
                "foreach ($argsForGuard in @(@{Port = 3249}, @{})) {\n"
                "  try { & $env:TEST_SCRIPT @argsForGuard; throw 'expected unsupported private-port stop' }\n"
                "  catch { if ($_.Exception.Message -notlike '*require -StartOnly*') { throw } }\n"
                "}\n"
                "& $env:TEST_SCRIPT -PythonPath $env:TEST_PYTHON -Port 3249 -StartOnly\n"
                "if ($launches.Count -ne 1 -or $env:FIREFLY_PORT -ne '3248' -or $env:PI_PROVIDER -ne 'no-leak') {\n"
                "  throw 'expected exactly one launch and restored env'\n"
                "}\n",
                encoding="utf-8",
            )
            result = subprocess.run(
                ["powershell.exe", "-NoLogo", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                cwd=root,
                env=dict(os.environ, TEST_SCRIPT=str(ROOT / "tools/restart-firefly.ps1"), TEST_PYTHON=sys.executable,
                         FIREFLY_RUNTIME_ROOT=str(root), FIREFLY_PORT="3248", FIREFLY_TEST_MARKER="preserved",
                         PI_PROVIDER="no-leak"),
                capture_output=True, timeout=20,
            )
            self.assertEqual(result.returncode, 0, result.stderr or result.stdout)


if __name__ == "__main__":
    unittest.main()


class LauncherDependencyCheckStderrTests(unittest.TestCase):
    """launch-firefly.ps1 must judge dependencies by exit code, not by stderr noise."""

    def _run_with_fake_python(self, body: str):
        # A bound, non-listening socket guarantees the launcher won't discover
        # a different service while it exercises the failed health probe.
        with socket.socket() as port, tempfile.TemporaryDirectory() as tmp:
            port.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            port.bind(('127.0.0.1', 0))
            fake = Path(tmp) / "fakepy.cmd"
            fake.write_text("@echo off\r\n" + body + "\r\n", encoding="ascii")
            return subprocess.run(
                ["powershell.exe", "-NoLogo", "-NoProfile", "-ExecutionPolicy", "Bypass",
                 "-File", str(ROOT / "tools" / "launch-firefly.ps1"),
                 "-PythonPath", str(fake), "-NoPopup", "-NoBrowser", "-Port", str(port.getsockname()[1])],
                cwd=ROOT, capture_output=True, timeout=60,
            )

    @unittest.skipUnless(sys.platform == "win32", "Windows launcher")
    @pytest.mark.allow_child('powershell', reason='Run the launcher stderr fixture with a temporary echo-only Python shim and no browser or popup')
    def test_stderr_warning_with_exit_zero_is_not_reported_as_missing_python(self):
        # The real trigger was requests' RequestsDependencyWarning on stderr; with
        # ErrorActionPreference=Stop PowerShell 5.1 turned it into "找不到可用的 Python".
        result = self._run_with_fake_python(
            "if \"%2\"==\"--names-only\" (echo RequestsDependencyWarning 1>&2 & exit /b 0)\r\nexit /b 1"
        )
        out = result.stdout.decode("utf-8", "replace") + result.stderr.decode("utf-8", "replace")
        self.assertNotIn("找不到可用的 Python", out)
        self.assertNotIn("依赖不完整", out)

    @unittest.skipUnless(sys.platform == "win32", "Windows launcher")
    @pytest.mark.allow_child('powershell', reason='Run the launcher with a temporary dependency-check shim that returns failure and no browser or popup')
    def test_missing_dependency_exit_code_still_blocks_launch(self):
        result = self._run_with_fake_python(
            "if \"%2\"==\"--names-only\" (echo RequestsDependencyWarning 1>&2 & echo Pillow-PIL & exit /b 1)\r\nexit /b 1"
        )
        out = result.stdout.decode("utf-8", "replace")
        self.assertEqual(result.returncode, 1, out)
        self.assertIn("Pillow-PIL", out)
        self.assertNotIn("找不到可用的 Python", out)