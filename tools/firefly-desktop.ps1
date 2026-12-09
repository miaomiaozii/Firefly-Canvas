param(
    [string]$PythonPath = '',
    [switch]$AutoStart,
    [switch]$NoBrowser,
    [switch]$NoPopup,
    [string]$StartupFolder = [Environment]::GetFolderPath('Startup'),
    [ValidateRange(1, 65535)][int]$Port = $(if ($env:FIREFLY_PORT) { [int]$env:FIREFLY_PORT } else { 3000 })
)

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$uri = "http://127.0.0.1:$Port/"
. (Join-Path $PSScriptRoot 'firefly-boot-logs.ps1')
. (Join-Path $PSScriptRoot 'firefly-desktop-links.ps1')
. (Join-Path $PSScriptRoot 'show-firefly-failure.ps1')

$script:server = $null
$script:boot = $null
$script:readyPath = $null
$script:restartPath = $null
$script:exitPath = $null
$script:controlClient = $null
$script:control = $null
$script:controlDialog = $null
$script:ready = $false
$script:wantBrowser = -not $AutoStart
$script:transition = ''
$script:deadline = $null
$script:graceDeadline = $null
$script:forceOffer = $null
$script:forcePromptOpen = $false
$script:timer = $null
$script:tray = $null
$script:context = $null
$script:failed = $false
$activation = $null
$mutex = $null
$ownsMutex = $false

function Get-FireflyDesktopKey {
    $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User
    $bytes = [Text.Encoding]::UTF8.GetBytes("$sid|$($root.ToUpperInvariant())|$Port")
    $sha = [Security.Cryptography.SHA256]::Create()
    try { return 'Local\FireflyCanvas-' + [BitConverter]::ToString($sha.ComputeHash($bytes)).Replace('-', '') }
    finally { $sha.Dispose() }
}

function Clear-FireflyReadyFile {
    if ($script:readyPath) {
        Remove-Item -LiteralPath $script:readyPath -ErrorAction SilentlyContinue
    }
}

function Stop-FireflyDesktopTree {
    $script:ready = $false
    $script:forceOffer = $null
    $script:graceDeadline = $null
    Clear-FireflyDesktopControl
    if ($script:server) {
        $script:server.Dispose()
        $script:server = $null
    }
    Clear-FireflyReadyFile
    foreach ($marker in @($script:restartPath, $script:exitPath)) {
        if ($marker) { Remove-Item -LiteralPath $marker -ErrorAction SilentlyContinue }
    }
}

function Start-FireflyDesktopService {
    $script:boot = New-FireflyBootLogPaths -LogDir $logDir
    $script:readyPath = $script:boot.Stdout + '.ready'
    $script:restartPath = $script:readyPath + '.restart'
    $script:exitPath = $script:readyPath + '.exit'
    $script:ready = $false
    Update-FireflyDesktopMenu
    $script:server = [FireflyDesktop.FireflyDesktopProcess]::new(
        $python, $root, $script:boot.Stdout, $script:boot.Stderr, $script:readyPath)
    $script:deadline = [DateTime]::UtcNow.AddSeconds(60)
}

function Show-FireflyDesktopError([string]$Message) {
    $script:failed = $true
    if ($script:timer) { $script:timer.Stop() }
    if ($script:tray) { $script:tray.Visible = $false }
    Stop-FireflyDesktopTree
    if ($script:boot) {
        $tail = Get-FireflyBootLogTail -LogDir $logDir -StderrPath $script:boot.Stderr -Lines 8
        if ($tail) { $Message += "`n`n启动日志末尾：`n$tail" }
    }
    $Message += "`n`n检查 Python 及依赖可双击「安装依赖.bat」。如果端口被其他程序使用，请先关闭它再试；托盘不会接管其他进程。`n日志目录：$logDir"
    Show-FireflyFailure -Message $Message -NoPopup:$NoPopup | Out-Host
    if ($script:context) { $script:context.ExitThread() }
}

function Update-FireflyDesktopMenu {
    $idle = -not $script:control -and -not $script:forcePromptOpen
    $available = $script:ready -and -not $script:transition -and $idle
    if ($restartItem) { $restartItem.Enabled = $available }
    if ($exitItem) { $exitItem.Enabled = $available }
    if ($forceItem) {
        $forceItem.Available = [bool]$script:forceOffer
        $forceItem.Enabled = $forceItem.Available -and $idle
    }
}

function New-FireflyDesktopControlClient {
    $handler = [Net.Http.HttpClientHandler]::new()
    $handler.UseProxy = $false
    $handler.AllowAutoRedirect = $false
    $handler.UseCookies = $false
    $client = [Net.Http.HttpClient]::new($handler)
    $client.Timeout = [TimeSpan]::FromSeconds(10)
    $client.MaxResponseContentBufferSize = 65536
    return $client
}

function New-FireflyDesktopControlRequest([string]$Action, [string]$ControlToken, [string]$DiscardToken) {
    $origin = "http://127.0.0.1:$Port"
    $request = [Net.Http.HttpRequestMessage]::new([Net.Http.HttpMethod]::Post, "$origin/api/service/restart/desktop")
    $request.Headers.Add('Origin', $origin)
    $request.Headers.Add('X-Firefly-Desktop-Control', $ControlToken)
    $body = @{ action = $Action }
    if ($DiscardToken) { $body.discard_token = $DiscardToken }
    $request.Content = [Net.Http.StringContent]::new(($body | ConvertTo-Json -Compress), [Text.Encoding]::UTF8, 'application/json')
    return $request
}

function Send-FireflyDesktopControl($Request) {
    return ,$script:controlClient.SendAsync($Request)
}

function New-FireflyDesktopConfirmationDialog([string]$Title, [string]$Message, [string]$DangerText) {
    $dialog = [Windows.Forms.Form]::new()
    $dialog.Text = $Title
    $dialog.AutoScaleMode = [Windows.Forms.AutoScaleMode]::Font
    $dialog.AutoSize = $true
    $dialog.AutoSizeMode = [Windows.Forms.AutoSizeMode]::GrowAndShrink
    $dialog.FormBorderStyle = [Windows.Forms.FormBorderStyle]::FixedDialog
    $dialog.StartPosition = [Windows.Forms.FormStartPosition]::CenterScreen
    $dialog.MinimizeBox = $dialog.MaximizeBox = $false
    $dialog.ShowInTaskbar = $false
    $body = [Windows.Forms.TableLayoutPanel]::new()
    $body.ColumnCount = 1
    $body.AutoSize = $true
    $body.Padding = [Windows.Forms.Padding]::new(16)
    $label = [Windows.Forms.Label]::new()
    $label.AutoSize = $true
    $label.MaximumSize = [Drawing.Size]::new(360, 0)
    $label.Text = $Message
    $buttons = [Windows.Forms.FlowLayoutPanel]::new()
    $buttons.AutoSize = $true
    $buttons.Anchor = [Windows.Forms.AnchorStyles]::Right
    $cancel = [Windows.Forms.Button]::new()
    $cancel.AutoSize = $true
    $cancel.Text = '取消'
    $cancel.DialogResult = [Windows.Forms.DialogResult]::Cancel
    $danger = [Windows.Forms.Button]::new()
    $danger.AutoSize = $true
    $danger.Text = $DangerText
    $danger.DialogResult = [Windows.Forms.DialogResult]::Yes
    $buttons.Controls.AddRange(@($cancel, $danger))
    $body.Controls.AddRange(@($label, $buttons))
    $dialog.Controls.Add($body)
    $dialog.AcceptButton = $dialog.CancelButton = $cancel
    $dialog.ActiveControl = $cancel
    return $dialog
}

function New-FireflyDesktopDiscardDialog([string]$Action, [long]$Count, [switch]$Final) {
    $verb = if ($Action -eq 'exit') { '退出' } else { '重启' }
    $title = if ($Final) { "确认放弃修改并${verb}" } else { "暂时无法${verb}" }
    $message = if ($Final) {
        "这 $Count 个项目的最近修改会丢失，将使用上次已保存版本。"
    } else {
        "有 $Count 个项目未保存到磁盘。你可以取消，回到画布重试保存。"
    }
    New-FireflyDesktopConfirmationDialog $title $message "仍然${verb}"
}

function New-FireflyDesktopForceDialog([string]$Reason) {
    New-FireflyDesktopConfirmationDialog '确认强制结束服务' "$Reason`n`n强制结束服务后，未保存的修改会丢失。" '强制结束'
}

function Show-FireflyDesktopDiscardDialog([string]$Action, [long]$Count, [switch]$Final) {
    if ($NoPopup) { return $false }
    Show-FireflyDesktopConfirmationDialog (New-FireflyDesktopDiscardDialog $Action $Count -Final:$Final)
}

function Show-FireflyDesktopForceDialog([string]$Reason) {
    if ($NoPopup) { return $false }
    Show-FireflyDesktopConfirmationDialog (New-FireflyDesktopForceDialog $Reason)
}

function Show-FireflyDesktopConfirmationDialog($Dialog) {
    $script:controlDialog = $Dialog
    try { return $dialog.ShowDialog() -eq [Windows.Forms.DialogResult]::Yes }
    finally {
        $script:controlDialog = $null
        $dialog.Dispose()
    }
}

function Show-FireflyDesktopNotice([string]$Message) {
    $Message | Out-Host
    if (-not $NoPopup) {
        try { [void][Windows.Forms.MessageBox]::Show($Message, '萤火画布', 'OK', 'Warning') }
        catch { '无法显示托盘提示。' | Out-Host }
    }
}

function Clear-FireflyDesktopControl {
    $control = $script:control
    $script:control = $null
    if ($control.Task) {
        if ($control.Task.Status -eq 'RanToCompletion') { $control.Task.Result.Dispose() }
        elseif ($script:controlClient) { $script:controlClient.CancelPendingRequests() }
    }
    if ($control.Request) { $control.Request.Dispose() }
    if ($script:controlDialog) { $script:controlDialog.DialogResult = [Windows.Forms.DialogResult]::Cancel }
    Update-FireflyDesktopMenu
}

function Complete-FireflyDesktopControl([string]$Message) {
    $control = $script:control
    try { if ($Message) { Show-FireflyDesktopNotice $Message } }
    finally { if ($script:control -eq $control) { Clear-FireflyDesktopControl } }
}

function Request-FireflyDesktopForce {
    $offer = $script:forceOffer
    if (-not $offer -or $script:control -or $script:forcePromptOpen -or
            -not [object]::ReferenceEquals($offer.Owner, $script:server) -or $offer.Owner.HasExited) { return }
    $script:forcePromptOpen = $true
    Update-FireflyDesktopMenu
    $approved = $false
    try { $approved = Show-FireflyDesktopForceDialog $offer.Reason }
    catch { Show-FireflyDesktopNotice '无法显示强制结束确认窗口，未强制结束服务。' }
    finally {
        $script:forcePromptOpen = $false
        Update-FireflyDesktopMenu
    }
    # WinForms pumps tray ticks in the modal loop; approval never transfers to a different owner or state.
    if (-not $approved -or $script:forceOffer -ne $offer -or
            -not [object]::ReferenceEquals($offer.Owner, $script:server) -or $offer.Owner.HasExited) { return }
    if ((-not $script:transition -and ((Test-Path -LiteralPath $script:restartPath -PathType Leaf) -or
            (Test-Path -LiteralPath $script:exitPath -PathType Leaf))) -or
            (-not $script:ready -and (Test-Path -LiteralPath $script:readyPath -PathType Leaf))) { return }
    # Disposal closes only this instance's private Job; a forced stop never authorizes a clean restart.
    $script:timer.Stop()
    if ($script:tray) { $script:tray.Visible = $false }
    Stop-FireflyDesktopTree
    $script:context.ExitThread()
}

function Offer-FireflyDesktopForce($Owner, [string]$Reason) {
    if (-not $Owner -or -not [object]::ReferenceEquals($Owner, $script:server) -or $Owner.HasExited) { return }
    $script:forceOffer = [pscustomobject]@{ Owner = $Owner; Reason = $Reason }
    if ($script:tray) { $script:tray.Visible = $true }
    Update-FireflyDesktopMenu
    Request-FireflyDesktopForce
}

function Complete-FireflyDesktopUnresponsiveControl($Control, [string]$Reason) {
    Clear-FireflyDesktopControl
    Offer-FireflyDesktopForce $Control.Owner $Reason
}

function Start-FireflyDesktopControlRequest($Control, [string]$DiscardToken) {
    try { $Control.Request = New-FireflyDesktopControlRequest $Control.Action $Control.Owner.ControlToken $DiscardToken }
    catch {
        Complete-FireflyDesktopControl '无法确认服务是否已受理请求。托盘不会强制停止服务。'
        return
    }
    try { $Control.Task = Send-FireflyDesktopControl $Control.Request }
    catch { Complete-FireflyDesktopUnresponsiveControl $Control '无法连接服务，无法确认是否已受理请求。' }
}

function Request-FireflyDesktopAction([ValidateSet('exit', 'restart')][string]$Action) {
    if (-not $script:ready -or $script:transition -or $script:control -or $script:forcePromptOpen -or
            -not $script:server -or $script:server.HasExited) { return }
    $script:forceOffer = $null
    $script:control = [pscustomobject]@{ Action = $Action; Owner = $script:server; Request = $null; Task = $null; AckDeadline = $null }
    Update-FireflyDesktopMenu
    Start-FireflyDesktopControlRequest $script:control
}

function Update-FireflyDesktopControl {
    $control = $script:control
    if (-not $control) { return }
    if ($control.AckDeadline -and [DateTime]::UtcNow -ge $control.AckDeadline) {
        Complete-FireflyDesktopUnresponsiveControl $control '未收到服务关闭标记，无法确认服务会停止。'
        return
    }
    if (-not $control.Task -or -not $control.Task.IsCompleted) { return }
    $task = $control.Task
    $control.Task = $null
    $message = '无法确认服务是否已受理请求。托盘不会强制停止服务。'
    $response = $detail = $unresponsive = $null
    try {
        $response = $task.GetAwaiter().GetResult()
        switch ([int]$response.StatusCode) {
            202 { $control.AckDeadline = [DateTime]::UtcNow.AddSeconds(2); return }
            409 {
                $body = $response.Content.ReadAsStringAsync().GetAwaiter().GetResult() | ConvertFrom-Json
                if ($body -is [pscustomobject]) { $detail = $body.detail }
            }
            { $_ -ge 400 -and $_ -lt 500 } { $message = '服务未同意此请求。托盘不会强制停止服务。' }
        }
    } catch {
        if ($task.IsCanceled) { $unresponsive = '检查保存状态的请求超时，无法确认服务是否已受理。' }
        elseif ($task.IsFaulted) { $unresponsive = '未收到服务响应，无法确认服务是否已受理请求。' }
    } finally {
        if ($response) { $response.Dispose() }
        $control.Request.Dispose()
        $control.Request = $null
    }
    if ($unresponsive) {
        Complete-FireflyDesktopUnresponsiveControl $control $unresponsive
        return
    }
    if ($detail -isnot [pscustomobject] -or $detail.code -isnot [string] -or $detail.code -cne 'UNSAVED_PROJECTS' -or
            ($detail.count -isnot [int] -and $detail.count -isnot [long]) -or $detail.count -le 0 -or
            $detail.discard_token -isnot [string] -or $detail.discard_token.Length -eq 0) {
        Complete-FireflyDesktopControl $message
        return
    }
    try {
        # #650：每次放弃都需两次确认；新的冲突回执不能沿用旧授权。
        $approved = (Show-FireflyDesktopDiscardDialog $control.Action $detail.count) -and $script:control -eq $control -and
            (Show-FireflyDesktopDiscardDialog $control.Action $detail.count -Final)
    } catch {
        if ($script:control -eq $control) {
            Complete-FireflyDesktopControl '无法显示确认窗口，未发送放弃修改的请求。托盘不会强制停止服务。'
        }
        return
    }
    # A modal dialog pumps timer events; a page-initiated transition may already have retired this request.
    if ($script:control -ne $control) { return }
    if ($approved) { Start-FireflyDesktopControlRequest $control $detail.discard_token }
    else { Clear-FireflyDesktopControl }
}

function Request-FireflyTransition([string]$Action) {
    $script:transition = $Action
    # Only the owned server's marker authorizes EOF, even when its HTTP response was lost.
    $script:deadline = $null
    $script:forceOffer = $null
    $script:server.RequestStop()
    $script:graceDeadline = [DateTime]::UtcNow.AddSeconds(30)
    Clear-FireflyDesktopControl
    if ($Action -eq 'exit' -and $script:tray) { $script:tray.Visible = $false }
}

function Update-FireflyDesktop {
    if ($activation.WaitOne(0)) { $script:wantBrowser = $true }
    if ($script:server -and -not $script:transition) {
        if (Test-Path -LiteralPath $script:restartPath -PathType Leaf) { Request-FireflyTransition 'restart' }
        elseif (Test-Path -LiteralPath $script:exitPath -PathType Leaf) { Request-FireflyTransition 'exit' }
    }
    if ($script:transition) {
        if (-not $script:server.HasExited) {
            if ($script:graceDeadline -and [DateTime]::UtcNow -ge $script:graceDeadline) {
                $script:graceDeadline = $null
                Offer-FireflyDesktopForce $script:server '等待服务正常停止超时。'
            }
            return
        }
        if ($script:transition -eq 'restart' -and
                (Get-Content -LiteralPath $script:restartPath -Raw -Encoding ASCII -ErrorAction SilentlyContinue) -cne 'clean') {
            throw '服务未正常完成关闭，已取消自动重启。'
        }
        Stop-FireflyDesktopTree
        if ($script:transition -eq 'exit') {
            $script:timer.Stop()
            $script:context.ExitThread()
            return
        }
        $script:transition = ''
        Start-FireflyDesktopService
    }
    if ($script:server.HasExited) { throw "服务进程提前退出（端口 $Port）。" }
    if (-not $script:ready) {
        if (Test-Path -LiteralPath $script:readyPath -PathType Leaf) {
            $script:ready = $true
            $script:forceOffer = $null
            Clear-FireflyReadyFile
            Clear-FireflyDesktopControl
        } elseif ($script:deadline -and [DateTime]::UtcNow -ge $script:deadline) {
            $script:deadline = $null
            Offer-FireflyDesktopForce $script:server '等待服务就绪超时。'
        }
    }
    Update-FireflyDesktopControl
    if ($script:ready -and -not $script:transition -and $script:wantBrowser) {
        $script:wantBrowser = $false
        if (-not $NoBrowser) {
            try { Start-Process -FilePath $uri }
            catch { Show-FireflyFailure -Message "无法打开浏览器。服务仍在运行，可以手动访问 $uri" -NoPopup:$NoPopup | Out-Host }
        }
    }
}

try {
    $logDir = Get-FireflyLogDir -RepoRoot $root
    $key = Get-FireflyDesktopKey
    # Create the activation event first so even a second launch during boot can ask the owner to open.
    $activation = [Threading.EventWaitHandle]::new($false, [Threading.EventResetMode]::AutoReset, "$key-open")
    $mutex = [Threading.Mutex]::new($false, "$key-owner")
    try { $ownsMutex = $mutex.WaitOne(0) }
    catch [Threading.AbandonedMutexException] { $ownsMutex = $true }
    if (-not $ownsMutex) {
        if (-not $AutoStart) { [void]$activation.Set() }
        exit 0
    }

    $env:FIREFLY_PORT = [string]$Port
    $python = Resolve-FireflyDesktopPython -RepoRoot $root -PythonPath $PythonPath
    Add-Type -AssemblyName System.Windows.Forms, System.Drawing, System.Net.Http
    Add-Type -Path (Join-Path $PSScriptRoot 'FireflyDesktopProcess.cs')

    $script:controlClient = New-FireflyDesktopControlClient
    $script:context = [Windows.Forms.ApplicationContext]::new()
    $script:tray = [Windows.Forms.NotifyIcon]::new()
    $icon = [Drawing.Icon]::new((Join-Path $root 'static\img\firefly-logo.ico'))
    $menu = [Windows.Forms.ContextMenuStrip]::new()
    $openItem = $menu.Items.Add('打开萤火画布')
    $restartItem = $menu.Items.Add('重启服务')
    $autoItem = $menu.Items.Add('开机自启')
    $exitItem = $menu.Items.Add('退出')
    $forceItem = $menu.Items.Add('强制结束（未保存的修改会丢失）')
    $openItem.add_Click({ $script:wantBrowser = $true })
    $restartItem.add_Click({ Request-FireflyDesktopAction 'restart' })
    $exitItem.add_Click({ Request-FireflyDesktopAction 'exit' })
    $forceItem.add_Click({ Request-FireflyDesktopForce })
    $autoItem.Enabled = [bool]$startupFolder
    if ($autoItem.Enabled) {
        $autoItem.Checked = Test-FireflyAutoStart -RepoRoot $root -Folder $startupFolder
        $autoItem.add_Click({
            try {
                Set-FireflyAutoStart -RepoRoot $root -Folder $startupFolder -Enabled (-not $autoItem.Checked)
                $autoItem.Checked = Test-FireflyAutoStart -RepoRoot $root -Folder $startupFolder
            } catch {
                Show-FireflyFailure -Message "未能修改开机自启：$($_.Exception.Message)" -NoPopup:$NoPopup | Out-Host
            }
        })
    }
    $script:tray.Icon = $icon
    $script:tray.Text = '萤火画布'
    $script:tray.ContextMenuStrip = $menu
    $script:tray.add_DoubleClick({ $script:wantBrowser = $true })

    Start-FireflyDesktopService
    $script:timer = [Windows.Forms.Timer]::new()
    $script:timer.Interval = 200
    $script:timer.add_Tick({
        try { Update-FireflyDesktop }
        catch { Show-FireflyDesktopError "萤火画布启动或运行失败：$($_.Exception.Message)" }
    })
    $script:tray.Visible = $true
    $script:timer.Start()
    [Windows.Forms.Application]::Run($script:context)
} catch {
    Show-FireflyDesktopError "无法启动萤火画布：$($_.Exception.Message)"
} finally {
    if ($script:timer) { $script:timer.Dispose() }
    Stop-FireflyDesktopTree
    if ($script:controlClient) { $script:controlClient.Dispose() }
    if ($script:tray) { $script:tray.Visible = $false; $script:tray.Dispose() }
    if ($menu) { $menu.Dispose() }
    if ($icon) { $icon.Dispose() }
    if ($script:context) { $script:context.Dispose() }
    if ($ownsMutex) { $mutex.ReleaseMutex() }
    if ($mutex) { $mutex.Dispose() }
    if ($activation) { $activation.Dispose() }
}
if ($script:failed) { exit 1 }
