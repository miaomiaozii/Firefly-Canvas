"""Windows owner/shortcut integration, with no real Startup or Desktop writes."""

import json
import os
import subprocess
import sys
import textwrap
import threading
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest

from tests.quiet_server import QuietThreadingHTTPServer

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows desktop launcher")


def run_powershell(tmp_path, script):
    ps = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    path = tmp_path / "verify.ps1"
    path.write_text("$ErrorActionPreference = 'Stop'\n" + textwrap.dedent(script), encoding="utf-8-sig")
    result = subprocess.run(
        [str(ps), "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-File", str(path)],
        env=dict(os.environ, TEST_REPO=str(ROOT), TEST_ROOT=str(tmp_path), TEST_PYTHON=sys.executable),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=45,
    )
    assert result.returncode == 0, result.stderr or result.stdout


@pytest.mark.allow_child('powershell', reason='Exercise the desktop owner with temporary Python scripts that only use local files and pipes')
def test_owned_child_graceful_stop_and_descendant_cleanup(tmp_path):
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "run-server.py").write_text(textwrap.dedent("""\
        import os
        import subprocess
        import sys
        from pathlib import Path

        assert sys.stdin.buffer.readline() == b"start\\n"
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        print("启动完成", flush=True)
        Path(os.environ["FIREFLY_DESKTOP_READY_FILE"]).write_text(str(child.pid))
        assert os.read(sys.stdin.fileno(), 1) == b""
        print("收到退出", file=sys.stderr, flush=True)
        # Deliberately leave the descendant alive; the owner must close its Job.
        """), encoding="utf-8")
    run_powershell(tmp_path, r"""
        Add-Type -Path "$env:TEST_REPO/tools/FireflyDesktopProcess.cs"
        $out = "$env:TEST_ROOT/boot.stdout"
        $err = "$env:TEST_ROOT/boot.stderr"
        $ready = "$env:TEST_ROOT/ready"
        $owner = [FireflyDesktop.FireflyDesktopProcess]::new($env:TEST_PYTHON, $env:TEST_ROOT, $out, $err, $ready)
        try {
            $until = [DateTime]::UtcNow.AddSeconds(8)
            while ((-not (Test-Path $ready)) -and -not $owner.HasExited -and [DateTime]::UtcNow -lt $until) {
                Start-Sleep -Milliseconds 30
            }
            $ownChild = Get-Process -Id ([int](Get-Content $ready))
            $owner.RequestStop()
            $until = [DateTime]::UtcNow.AddSeconds(8)
            while ((-not $owner.HasExited) -and [DateTime]::UtcNow -lt $until) { Start-Sleep -Milliseconds 30 }
            if (-not $owner.HasExited) { throw 'The owner did not deliver EOF' }
            if ($ownChild.HasExited) { throw 'Fixture did not leave a descendant' }
        } finally { $owner.Dispose() }
        if (-not $ownChild.WaitForExit(4000)) { throw 'Job did not clean its descendant' }
    """)
    assert (tmp_path / "boot.stdout").read_text(encoding="utf-8").strip() == "启动完成"
    assert (tmp_path / "boot.stderr").read_text(encoding="utf-8").strip() == "收到退出"


@pytest.mark.allow_child('powershell', reason='Compare control tokens with two temporary Python children; no tray, listeners, or user data')
def test_desktop_control_token_is_read_only_and_unique_per_child(tmp_path):
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "run-server.py").write_text(textwrap.dedent("""\
        import os
        import sys
        from pathlib import Path

        assert sys.stdin.buffer.readline() == b"start\\n"
        print(os.environ.get("FIREFLY_DESKTOP_CONTROL_TOKEN", "missing"))
        Path(os.environ["FIREFLY_DESKTOP_READY_FILE"]).touch()
        assert os.read(sys.stdin.fileno(), 1) == b""
        """), encoding="utf-8")
    run_powershell(tmp_path, r"""
        Add-Type -Path "$env:TEST_REPO/tools/FireflyDesktopProcess.cs"
        $env:FIREFLY_DESKTOP_CONTROL_TOKEN = 'caller sentinel'
        $previous = $null
        foreach ($instance in 1, 2) {
            $prefix = "$env:TEST_ROOT/boot-$instance"
            $owner = [FireflyDesktop.FireflyDesktopProcess]::new(
                $env:TEST_PYTHON, $env:TEST_ROOT, "$prefix.stdout", "$prefix.stderr", "$prefix.ready")
            try {
                $property = $owner.GetType().GetProperty('ControlToken')
                if (-not $property -or $property.CanWrite -or $owner.ControlToken -cnotmatch '^[0-9a-f]{64}$') {
                    throw 'Expected a read-only random hex control token'
                }
                if ($owner.ControlToken -ceq $previous) { throw 'Token reused across children' }
                $previous = $owner.ControlToken
                $until = [DateTime]::UtcNow.AddSeconds(4)
                while (-not (Test-Path "$prefix.ready") -and -not $owner.HasExited -and [DateTime]::UtcNow -lt $until) {
                    Start-Sleep -Milliseconds 20
                }
                if (-not (Test-Path "$prefix.ready")) { throw 'Child did not report readiness' }
                $owner.RequestStop()
                $until = [DateTime]::UtcNow.AddSeconds(4)
                while (-not $owner.HasExited -and [DateTime]::UtcNow -lt $until) { Start-Sleep -Milliseconds 20 }
                if (-not $owner.HasExited) { throw 'Child did not receive EOF' }
            } finally { $owner.Dispose() }
            if ((Get-Content "$prefix.stdout") -cne $previous) { throw 'Child received the wrong token' }
            if ($env:FIREFLY_DESKTOP_CONTROL_TOKEN -cne 'caller sentinel') { throw 'Caller environment changed' }
        }
    """)


TRAY_FUNCTIONS = r"""
    Add-Type -AssemblyName System.Windows.Forms, System.Drawing, System.Net.Http
    $tokens = $errors = $null
    $ast = [System.Management.Automation.Language.Parser]::ParseFile(
        "$env:TEST_REPO/tools/firefly-desktop.ps1", [ref]$tokens, [ref]$errors)
    if ($errors) { throw ($errors | Out-String) }
    foreach ($fn in $ast.FindAll({ param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] }, $false)) {
        . ([scriptblock]::Create($fn.Extent.Text))
    }
"""


@pytest.mark.allow_child('powershell', reason='Exercise the native tray controller with in-memory HTTP results, no network or visible UI')
def test_tray_control_protocol_and_confirmation(tmp_path):
    run_powershell(tmp_path, TRAY_FUNCTIONS + r"""
        $Port = 49152
        $opaque = 'opaque " token+/= 雪'

        function Initialize-TrayCase {
            $script:ready = $false
            $script:control = $null
            $script:controlDialog = $null
            $script:transition = ''
            $script:deadline = [DateTime]::UtcNow.AddSeconds(60)
            $script:graceDeadline = $null
            $script:forceOffer = $null
            $script:forcePromptOpen = $false
            $script:wantBrowser = $false
            $script:server = [pscustomobject]@{ HasExited = $false; ControlToken = 'native-only'; Stops = 0; Disposed = 0 }
            $script:server | Add-Member ScriptMethod RequestStop {
                if (-not ((Test-Path -LiteralPath $script:restartPath) -or (Test-Path -LiteralPath $script:exitPath))) {
                    throw 'Stopped without an owned marker'
                }
                $this.Stops++
            }
            $script:server | Add-Member ScriptMethod Dispose { $this.Disposed++; $this.HasExited = $true }
            $script:timer = [pscustomobject]@{}
            $script:timer | Add-Member ScriptMethod Stop {}
            $script:context = [pscustomobject]@{ Exits = 0 }
            $script:context | Add-Member ScriptMethod ExitThread { $this.Exits++ }
            $script:tray = [pscustomobject]@{ Visible = $true }
            $script:activation = [pscustomobject]@{}
            $activation | Add-Member ScriptMethod WaitOne { return $false }
            $script:readyPath = Join-Path $env:TEST_ROOT 'owned.ready'
            $script:restartPath = $script:readyPath + '.restart'
            $script:exitPath = $script:readyPath + '.exit'
            Remove-Item -LiteralPath @($script:readyPath, $script:restartPath, $script:exitPath) -ErrorAction SilentlyContinue
            $script:requests = [Collections.Generic.List[object]]::new()
            $script:prompts = [Collections.Generic.List[string]]::new()
            $script:forcePrompts = [Collections.Generic.List[string]]::new()
            $script:notices = [Collections.Generic.List[string]]::new()
            $script:responses = [Collections.Generic.Queue[object]]::new()
            $script:restartItem = [Windows.Forms.ToolStripMenuItem]::new()
            $script:exitItem = [Windows.Forms.ToolStripMenuItem]::new()
            $script:forceItem = [Windows.Forms.ToolStripMenuItem]::new()
            $script:forceItem.Enabled = $false
        }
        function Send-FireflyDesktopControl($Request) {
            if ($Request.Method.Method -cne 'POST' -or
                $Request.RequestUri.AbsoluteUri -cne "http://127.0.0.1:$Port/api/service/restart/desktop" -or
                @($Request.Headers.GetValues('Origin'))[0] -cne "http://127.0.0.1:$Port" -or
                @($Request.Headers.GetValues('X-Firefly-Desktop-Control'))[0] -cne 'native-only' -or
                $Request.Content.Headers.ContentType.MediaType -cne 'application/json') { throw 'Incorrect desktop transport' }
            $payload = $Request.Content.ReadAsStringAsync().GetAwaiter().GetResult() | ConvertFrom-Json
            if ($payload.action -cne $action) { throw 'Incorrect action' }
            $script:requests.Add($payload)
            $source = [Threading.Tasks.TaskCompletionSource[Net.Http.HttpResponseMessage]]::new()
            if ($script:outcome -eq 'force-fault') {
                $source.SetException([Net.Http.HttpRequestException]::new('Offline fixture'))
            } elseif ($script:responses.Count) {
                $response = $script:responses.Dequeue()
                if ($null -eq $response) { $source.SetCanceled() } else { $source.SetResult($response) }
            }
            return ,$source.Task
        }
        function Add-Response([int]$Status, $Detail) {
            $response = [Net.Http.HttpResponseMessage]::new([Net.HttpStatusCode]$Status)
            if ($null -ne $Detail) {
                $response.Content = [Net.Http.StringContent]::new((@{detail = $Detail} | ConvertTo-Json -Compress))
            }
            $script:responses.Enqueue($response)
        }
        function Show-FireflyDesktopDiscardDialog([string]$Action, [long]$Count, [switch]$Final) {
            if ($Action -cne $action -or $exitItem.Enabled -or $restartItem.Enabled) { throw 'Prompt did not guard its action' }
            $script:prompts.Add("${Count}:$([bool]$Final)")
            Request-FireflyDesktopAction $Action
            if ($script:outcome -eq 'prompt-error') { throw 'Desktop not available' }
            if ($script:outcome -eq 'warning-cancel') { return $false }
            if ($script:outcome -eq 'superseded' -and $Final) {
                [IO.File]::WriteAllText($script:restartPath, '')
                Update-FireflyDesktop
            }
            return $script:outcome -ne 'confirm-cancel' -or -not $Final
        }
        function Show-FireflyDesktopNotice([string]$Message) { $script:notices.Add($Message) }

        $realForcePrompt = ${function:Show-FireflyDesktopForceDialog}
        function Show-FireflyDesktopForceDialog([string]$Reason) {
            if ($exitItem.Enabled -or $restartItem.Enabled -or $forceItem.Enabled -or $script:server.Disposed) {
                throw 'Force confirmation did not guard against reentry or ran after disposal'
            }
            $script:forcePrompts.Add($Reason)
            Request-FireflyDesktopForce
            switch ($script:outcome) {
                { $_ -in @('force-approve', 'grace-approve', 'boot-approve') } { return $true }
                'force-late-marker' {
                    [IO.File]::WriteAllText($script:exitPath, '')
                    return $true
                }
                'force-replaced' {
                    $script:server = [pscustomobject]@{ HasExited = $false; ControlToken = 'native-only'; Disposed = 0 }
                    $script:server | Add-Member ScriptMethod Dispose { $this.Disposed++ }
                    return $true
                }
                'force-retry' { return $script:forcePrompts.Count -eq 2 }
                'force-superseded' {
                    [IO.File]::WriteAllText($script:exitPath, '')
                    Update-FireflyDesktop
                    return $true
                }
                'force-owner-exited' {
                    $script:server.HasExited = $true
                    return $true
                }
                'force-prompt-error' { throw 'Desktop not available' }
                default { return $false }
            }
        }

        function Test-ControlOutcome {
            $action = if ($script:outcome -eq 'changed') { 'restart' } else { 'exit' }
            Update-FireflyDesktopMenu
            Request-FireflyDesktopAction $action
            if ($script:requests.Count -or $exitItem.Enabled -or $restartItem.Enabled -or $forceItem.Enabled) {
                throw 'Tray actions available during ordinary boot'
            }
            $script:ready = $true
            $script:transition = 'restart'
            Update-FireflyDesktopMenu
            Request-FireflyDesktopAction $action
            if ($script:requests.Count -or $exitItem.Enabled -or $restartItem.Enabled) { throw 'Sent request during boot or transition' }
            $script:transition = ''
            Update-FireflyDesktopMenu
            if (-not ($exitItem.Enabled -and $restartItem.Enabled)) { throw 'Ready tray actions should be enabled' }
            switch ($script:outcome) {
                'timeout' { $script:responses.Enqueue($null) }
                'invalid-count' { Add-Response 409 @{code='UNSAVED_PROJECTS'; count='4'; discard_token=$opaque} }
                'invalid-code' { Add-Response 409 @{code=@('UNSAVED_PROJECTS'); count=4; discard_token=$opaque} }
                'denied' { Add-Response 403 }
                default { Add-Response 409 @{code='UNSAVED_PROJECTS'; count=4; discard_token=$opaque} }
            }
            if ($script:outcome -eq 'changed') {
                Add-Response 409 @{code='UNSAVED_PROJECTS'; count=5; discard_token='different'}
                Add-Response 202
            }
            Request-FireflyDesktopAction $action
            Request-FireflyDesktopAction $action
            if ($script:requests.Count -ne 1 -or $script:requests[0].PSObject.Properties['discard_token'] -or
                    $restartItem.Enabled -or $exitItem.Enabled) { throw 'Initial request sent wrong payload or failed to guard' }
            Update-FireflyDesktopControl
            if ($script:outcome -eq 'superseded') {
                if (($script:prompts -join ',') -cne '4:False,4:True' -or $script:requests.Count -ne 1 -or
                    $script:server.Stops -ne 1 -or $script:control -or $script:transition -cne 'restart' -or
                    $script:notices.Count -or $script:forcePrompts.Count -or $forceItem.Enabled -or $restartItem.Enabled -or $exitItem.Enabled) {
                    throw 'A page marker must retire the pending tray action before it can send discard authorization'
                }
                return
            }
            switch ($script:outcome) {
                'warning-cancel' { $expected = '4:False' }
                'prompt-error' { $expected = '4:False' }
                'confirm-cancel' { $expected = '4:False,4:True' }
                'changed' {
                    if ($script:requests.Count -ne 2 -or $script:requests[1].discard_token -cne $opaque) {
                        throw 'Initial token was not sent verbatim after both confirmations'
                    }
                    Update-FireflyDesktopControl
                    if ($script:requests.Count -ne 3 -or $script:requests[2].discard_token -cne 'different') {
                        throw 'Changed token did not require a renewed decision'
                    }
                    Update-FireflyDesktopControl
                    if ($script:transition -or $exitItem.Enabled -or $restartItem.Enabled) {
                        throw '202 must wait for a server marker without enabling competing requests'
                    }
                    $script:control.AckDeadline = [DateTime]::UtcNow.AddSeconds(-1)
                    Update-FireflyDesktopControl
                    $expected = '4:False,4:True,5:False,5:True'
                }
                default { $expected = '' }
            }
            if (($script:prompts -join ',') -cne $expected) { throw 'Incorrect warning / confirmation sequence' }
            if ($script:transition -or $script:control -or -not ($exitItem.Enabled -and $restartItem.Enabled)) {
                throw 'Canceled, denied or unknown action left an unexpected transition'
            }
            if ($script:outcome -in @('warning-cancel', 'confirm-cancel')) {
                if ($script:notices.Count) { throw 'Cancellation displayed an error' }
            } elseif ($script:outcome -in @('timeout', 'changed')) {
                if ($script:forcePrompts.Count -ne 1 -or -not $forceItem.Enabled -or $script:notices.Count) {
                    throw 'Timeout must offer a separate force confirmation and retain it after Cancel'
                }
            } elseif ($script:notices.Count -ne 1 -or $script:notices[0] -notlike '*不会强制停止服务*') {
                throw 'Unknown or denied request must show a safe notice'
            }
            if ($script:server.Disposed -or $script:server.Stops) { throw 'A protocol outcome stopped the child without consent' }
            if ($script:outcome -notin @('timeout', 'changed') -and ($script:forcePrompts.Count -or $forceItem.Enabled)) {
                throw 'A responsive server denial or discard cancellation must not offer force'
            }
            if ($script:outcome -ne 'changed' -and $script:requests.Count -ne 1) { throw 'Unexpected retry' }
        }

        function Test-ForceOutcome {
            $owner = $script:server
            $action = 'exit'
            # A discard approval higher on the PowerShell stack must never stand in for force consent.
            $approved = $true
            switch -Wildcard ($script:outcome) {
                'boot-*' {
                    $script:deadline = [DateTime]::UtcNow.AddSeconds(-1)
                    Update-FireflyDesktop
                    if ($script:requests.Count -or $owner.Stops) {
                        throw 'Unready child must not get HTTP control or graceful EOF without a marker'
                    }
                    if ($script:outcome -eq 'boot-recovers') {
                        if (-not $forceItem.Enabled -or $exitItem.Enabled -or $restartItem.Enabled) {
                            throw 'Unready child did not keep a separate force affordance after Cancel'
                        }
                        [IO.File]::WriteAllText($script:readyPath, '')
                        Update-FireflyDesktop
                        Request-FireflyDesktopForce
                        if ($forceItem.Enabled -or -not $exitItem.Enabled -or -not $restartItem.Enabled -or $owner.Disposed) {
                            throw 'Ready marker did not retire the boot force offer'
                        }
                    }
                }
                'grace-*' {
                    $script:ready = $true
                    $action = if ($script:outcome -eq 'grace-approve') { 'restart' } else { 'exit' }
                    $marker = if ($action -eq 'restart') { $script:restartPath } else { $script:exitPath }
                    [IO.File]::WriteAllText($marker, '')
                    Update-FireflyDesktop
                    if ($owner.Stops -ne 1 -or $owner.Disposed -or $script:forcePrompts.Count -or $forceItem.Enabled -or
                        $script:transition -cne $action -or -not $script:graceDeadline) {
                        throw 'Graceful marker must start a bounded wait without prompting or killing'
                    }
                    $script:graceDeadline = [DateTime]::UtcNow.AddSeconds(-1)
                    Update-FireflyDesktop
                    if ($script:outcome -eq 'grace-cancel') {
                        Update-FireflyDesktop
                        if ($script:transition -cne 'exit' -or -not $script:tray.Visible -or -not $forceItem.Enabled -or
                            $script:context.Exits -or $owner.Disposed -or $owner.Stops -ne 1) {
                            throw 'Canceled force must preserve graceful waiting and a usable tray'
                        }
                        $owner.HasExited = $true
                        Update-FireflyDesktop
                        if ($script:context.Exits -ne 1 -or $owner.Disposed -ne 1 -or (Test-Path $marker)) {
                            throw 'Cancel must still permit normal completion and owned-marker cleanup'
                        }
                    }
                }
                'no-owner' {
                    $script:server = $null
                    $script:ready = $true
                    Update-FireflyDesktopMenu
                    Request-FireflyDesktopForce
                    if ($forceItem.Enabled -or $script:forcePrompts.Count -or $script:context.Exits -or $owner.Disposed) {
                        throw 'No force path without an owned handle'
                    }
                    return
                }
                default {
                    $script:ready = $true
                    if ($script:outcome -ne 'force-fault') { $script:responses.Enqueue($null) }
                    Request-FireflyDesktopAction $action
                    Update-FireflyDesktopControl
                    if ($script:outcome -eq 'force-late-marker') { Update-FireflyDesktop }
                    if ($script:outcome -in @('force-superseded', 'force-late-marker') -and
                            ($owner.Stops -ne 1 -or $script:transition -cne 'exit' -or $forceItem.Enabled)) {
                        throw 'Graceful marker did not retire the unresponsive request offer'
                    }
                    if ($script:outcome -eq 'force-replaced' -and (-not $script:server -or $script:server.Disposed)) {
                        throw 'Force approval was transferred to a different owner'
                    }
                    if ($script:outcome -eq 'force-prompt-error' -and ($script:notices.Count -ne 1 -or -not $forceItem.Enabled)) {
                        throw 'Cannot show force dialog: remain non-destructive and offer retry'
                    }
                    if ($script:outcome -eq 'force-retry') {
                        if ($owner.Disposed -or -not $forceItem.Enabled -or $script:forcePrompts.Count -ne 1) {
                            throw 'Initial Cancel did not retain an actionable force offer'
                        }
                        Request-FireflyDesktopForce
                    }
                }
            }
            $promptCount = if ($script:outcome -eq 'force-retry') { 2 } else { 1 }
            if ($script:forcePrompts.Count -ne $promptCount) { throw 'Unexpected number of separate force confirmations' }
            if ($script:outcome -in @('force-approve', 'grace-approve', 'boot-approve', 'force-retry')) {
                if ($owner.Disposed -ne 1 -or $script:server -or $script:context.Exits -ne 1 -or $forceItem.Enabled) {
                    throw 'Only an explicit confirmation may dispose the owned child and exit (never auto-restart)'
                }
                if ((Test-Path $script:restartPath) -or (Test-Path $script:exitPath)) {
                    throw 'Forced termination did not clean owned markers'
                }
            } elseif ($script:outcome -ne 'grace-cancel' -and ($owner.Disposed -or $script:context.Exits)) {
                throw 'Force without live, current owner and affirmative confirmation'
            }
        }

        foreach ($outcome in @('warning-cancel', 'confirm-cancel', 'changed', 'timeout', 'invalid-count', 'invalid-code',
                'denied', 'prompt-error', 'superseded', 'force-fault', 'force-approve', 'force-superseded',
                'force-late-marker', 'force-replaced', 'force-retry', 'force-owner-exited', 'force-prompt-error',
                'grace-cancel', 'grace-approve', 'boot-recovers',
                'boot-approve', 'no-owner')) {
            $script:outcome = $outcome
            Initialize-TrayCase
            try {
                if ($outcome -like 'force-*' -or $outcome -like 'grace-*' -or $outcome -like 'boot-*' -or $outcome -eq 'no-owner') {
                    Test-ForceOutcome
                } else {
                    Test-ControlOutcome
                }
            } catch {
                throw "${outcome}: $($_.Exception.Message) [$($_.InvocationInfo.PositionMessage)]"
            } finally {
                $restartItem.Dispose()
                $exitItem.Dispose()
                $forceItem.Dispose()
            }
        }

        $dialog = New-FireflyDesktopForceDialog '服务停止超时。'
        try {
            $cancel = $dialog.CancelButton
            $buttons = @($cancel.Parent.Controls | Where-Object { $_ -is [Windows.Forms.Button] })
            $danger = @($buttons | Where-Object { $_ -ne $cancel })[0]
            $label = @($cancel.Parent.Parent.Controls | Where-Object { $_ -is [Windows.Forms.Label] })[0]
            if ($buttons.Count -ne 2 -or $cancel.Text -cne '取消' -or $dialog.AcceptButton -ne $cancel -or
                $dialog.ActiveControl -ne $cancel -or $cancel.DialogResult -ne [Windows.Forms.DialogResult]::Cancel -or
                $danger.DialogResult -ne [Windows.Forms.DialogResult]::Yes -or $danger.Text -cne '强制结束') {
                throw 'Force dialog must default to Cancel with a separate explicit force button'
            }
            if ($dialog.Text -cnotmatch '强制结束' -or $label.Text -cnotmatch '未保存的修改会丢失' -or
                $label.Text -cnotmatch '服务停止超时' -or $label.Text -cmatch '安全退出') {
                throw 'Force confirmation must disclose its reason and data loss, not promise safe exit'
            }
        } finally { $dialog.Dispose() }
        $NoPopup = $true
        if (& $realForcePrompt '服务停止超时。') { throw 'NoPopup implicitly confirmed force' }
    """)


@pytest.mark.allow_child('powershell', reason='Exercise HttpClient only against a test-owned ephemeral loopback HTTP fixture')
def test_tray_local_http_transport_does_not_redirect_and_times_out(tmp_path, monkeypatch):
    received = []
    release = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def do_POST(self):
            body = self.rfile.read(int(self.headers['Content-Length']))
            received.append((self.path, self.headers, json.loads(body)))
            if len(received) > 1:
                release.wait(timeout=4)
                return
            self.send_response(307)
            self.send_header('Location', '/must-not-follow')
            self.send_header('Content-Length', '0')
            self.end_headers()

        def log_message(self, *_args):
            pass

    with QuietThreadingHTTPServer(('127.0.0.1', 0), Handler) as http:
        listener = threading.Thread(target=http.serve_forever, kwargs={'poll_interval': 0.02}, daemon=True)
        listener.start()
        port = http.server_port
        monkeypatch.setenv('TEST_TRAY_PORT', str(port))
        try:
            run_powershell(tmp_path, TRAY_FUNCTIONS + r"""
                $Port = [int]$env:TEST_TRAY_PORT
                $script:controlClient = New-FireflyDesktopControlClient
                try {
                    if ($script:controlClient.Timeout.TotalSeconds -ne 10) { throw 'Request deadline changed' }
                    $request = New-FireflyDesktopControlRequest 'exit' 'fixture-token'
                    try {
                        $response = (Send-FireflyDesktopControl $request).GetAwaiter().GetResult()
                        try { if ([int]$response.StatusCode -ne 307) { throw 'Redirect was followed' } }
                        finally { $response.Dispose() }
                    } finally { $request.Dispose() }
                } finally { $script:controlClient.Dispose() }
                $script:controlClient = New-FireflyDesktopControlClient
                try {
                    # Limit only the deliberately stalled request, not the first HTTP connection's cold start.
                    $script:controlClient.Timeout = [TimeSpan]::FromMilliseconds(200)
                    $request = New-FireflyDesktopControlRequest 'restart' 'fixture-token' 'opaque payload'
                    try {
                        $task = Send-FireflyDesktopControl $request
                        try { [void]$task.GetAwaiter().GetResult() }
                        catch { if (-not $task.IsCanceled) { throw } }
                        if (-not $task.IsCanceled) { throw 'Expected timeout instead of a response' }
                    } finally { $request.Dispose() }
                } finally { $script:controlClient.Dispose() }
            """)
        finally:
            release.set()
            http.shutdown()
            listener.join(timeout=2)
    assert [path for path, _, _ in received] == ['/api/service/restart/desktop'] * 2
    assert [body for _, _, body in received] == [{'action': 'exit'}, {'action': 'restart', 'discard_token': 'opaque payload'}]
    for _, headers, _ in received:
        assert headers.get_all('Origin') == [f'http://127.0.0.1:{port}']
        assert headers.get_all('X-Firefly-Desktop-Control') == ['fixture-token']
        assert headers['Content-Type'].startswith('application/json')


@pytest.mark.allow_child('powershell', reason='Inspect real WinForms confirmation controls without showing dialogs or launching a tray')
def test_tray_discard_dialog_defaults_to_cancel_at_both_stages(tmp_path):
    run_powershell(tmp_path, TRAY_FUNCTIONS + r"""
        foreach ($action in 'exit', 'restart') {
            foreach ($final in $false, $true) {
                $dialog = New-FireflyDesktopDiscardDialog $action 17 -Final:$final
                try {
                    $cancel = $dialog.CancelButton
                    $buttons = @($cancel.Parent.Controls | Where-Object { $_ -is [Windows.Forms.Button] })
                    $danger = @($buttons | Where-Object { $_ -ne $cancel })[0]
                    $expectedDanger = if ($action -eq 'exit') { '仍然退出' } else { '仍然重启' }
                    $label = @($cancel.Parent.Parent.Controls | Where-Object { $_ -is [Windows.Forms.Label] })[0]
                    if ($buttons.Count -ne 2 -or $cancel.Text -cne '取消' -or $dialog.AcceptButton -ne $cancel -or
                        $dialog.ActiveControl -ne $cancel -or $cancel.DialogResult -ne [Windows.Forms.DialogResult]::Cancel -or
                        $danger.DialogResult -ne [Windows.Forms.DialogResult]::Yes -or $danger.Text -cne $expectedDanger) {
                        throw 'Expected Cancel to be default, with a separate explicit danger action'
                    }
                    if ($final -and $label.Text -cnotmatch '最近修改会丢失，将使用上次已保存版本') { throw 'Missing loss disclosure' }
                    if (-not $final -and $label.Text -cnotmatch '17 个项目未保存到磁盘') { throw 'Missing project count' }
                } finally { $dialog.Dispose() }
            }
        }
        $NoPopup = $true
        if (Show-FireflyDesktopDiscardDialog 'exit' 1) { throw 'NoPopup implicitly confirmed data loss' }
    """)


@pytest.mark.allow_child('powershell', reason='Exercise shortcut creation with temporary Desktop, Programs, and Startup folders without launching shortcuts')
def test_shortcut_preserves_other_install_and_autostart_is_opt_in(tmp_path):
    run_powershell(tmp_path, r"""
        . "$env:TEST_REPO/tools/firefly-desktop-links.ps1"
        $desktop = "$env:TEST_ROOT/desktop"
        $programs = "$env:TEST_ROOT/programs"
        $startup = "$env:TEST_ROOT/startup"
        & "$env:TEST_REPO/tools/install-firefly-shortcuts.ps1" -DesktopFolder $desktop -ProgramsFolder $programs -NoPopup
        $shell = New-Object -ComObject WScript.Shell
        $path = Get-FireflyDesktopLinkPath -Folder $desktop
        foreach ($folder in @($desktop, $programs)) {
            $file = Get-FireflyDesktopLinkPath -Folder $folder
            if (-not (Test-Path -LiteralPath $file -PathType Leaf)) { throw 'Missing app shortcut' }
            $link = $shell.CreateShortcut($file)
            if ($link.TargetPath -notlike '*\wscript.exe' -or $link.Arguments -notlike '*open-firefly-desktop.vbs"') {
                throw 'Unexpected shortcut target'
            }
        }
        $foreign = $shell.CreateShortcut($path)
        $foreign.Arguments = 'unrelated'
        $foreign.Save()
        $rejected = $false
        try { New-FireflyDesktopLink -RepoRoot $env:TEST_REPO -Folder $desktop }
        catch { $rejected = $true }
        if (-not $rejected -or $shell.CreateShortcut($path).Arguments -ne 'unrelated') { throw 'Replaced unrelated shortcut' }
        if (Test-FireflyAutoStart -RepoRoot $env:TEST_REPO -Folder $startup) { throw 'Unexpected autostart' }
        Set-FireflyAutoStart -RepoRoot $env:TEST_REPO -Folder $startup -Enabled $true
        if (-not (Test-FireflyAutoStart -RepoRoot $env:TEST_REPO -Folder $startup)) { throw 'Autostart not enabled' }
        Set-FireflyAutoStart -RepoRoot $env:TEST_REPO -Folder $startup -Enabled $false
        if (Test-Path -LiteralPath (Get-FireflyDesktopLinkPath -Folder $startup)) { throw 'Autostart was not removed' }
    """)
