param(
    [string]$PythonPath = '',
    [ValidateRange(1, 65535)][int]$Port = $(if ($env:FIREFLY_PORT) { [int]$env:FIREFLY_PORT } else { 3000 }),
    [switch]$StartOnly
)

$ErrorActionPreference = 'Stop'
if ($Port -ne 3000 -and -not $StartOnly) {
    throw 'Non-default ports require -StartOnly; the manual restart only operates on port 3000.'
}
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$uri = 'http://127.0.0.1:3000/'
. (Join-Path $PSScriptRoot 'firefly-boot-logs.ps1')

function Resolve-Python {
    if ($PythonPath) {
        if (Test-Path -LiteralPath $PythonPath -PathType Leaf) { return $PythonPath }
        if ($StartOnly) { throw "Python interpreter not found: $PythonPath" }
    }
    $bundled = Join-Path $root 'python\python.exe'
    if (Test-Path -LiteralPath $bundled) { return $bundled }
    return 'python.exe'
}

function Stop-FireflyServer {
    $killed = $false
    # 1) Kill whatever is listening on port 3000 (most accurate).
    $conns = Get-NetTCPConnection -LocalPort 3000 -State Listen -ErrorAction SilentlyContinue
    if ($conns) {
        foreach ($conn in $conns) {
            try {
                Stop-Process -Id $conn.OwningProcess -Force -ErrorAction Stop
                Write-Host "[RESTART] Stopped server PID $($conn.OwningProcess) (port 3000)"
                $killed = $true
            } catch {
                # Process may already have exited.
            }
        }
    }
    # 2) Kill orphaned python processes still running run-server.py / main.py.
    # #293：仅在端口未命中时才做全表扫——Get-CimInstance Win32_Process 在重载机上可挂 >200s，
    # 端口已命中则服务必死，无需再扫；扫描自身也降级为 SilentlyContinue+超时守卫。
    if (-not $killed) {
        $procs = Get-CimInstance Win32_Process -Filter "Name='python.exe' or Name='pythonw.exe'" -ErrorAction SilentlyContinue |
            Where-Object { $_.CommandLine -match 'run-server\.py|main\.py' }
        if ($procs) {
            foreach ($proc in $procs) {
                try {
                    Stop-Process -Id $proc.ProcessId -Force -ErrorAction Stop
                    Write-Host "[RESTART] Stopped orphan server PID $($proc.ProcessId)"
                    $killed = $true
                } catch {
                    # Ignore; already handled above or gone.
                }
            }
        }
    }
    if (-not $killed) {
        Write-Host "[RESTART] No running Firefly server found."
    }
    # Give the OS a moment to release the port.
    Start-Sleep -Milliseconds 800
}

function Start-FireflyServer {
    $py = Resolve-Python
    # issue #364：不再重定向到 data\ 下的 server.*.log（固定名、下次启动直接盖掉）。每次启动一对带 UTC 时间戳的 boot 日志，只兜「日志配置生效之前就崩」的现场；
    # 服务自己的日志走 logs\server.log（UTF-8、追加、7 天 / 100MB 轮转，见 firefly_server_log.py）。
    $logDir = Get-FireflyLogDir -RepoRoot $root
    $boot = New-FireflyBootLogPaths -LogDir $logDir
    $stdout = $boot.Stdout
    $stderr = $boot.Stderr
    # 不设 UTF-8，Windows 子进程按 GBK 码页写，中文日志全成乱码。
    $env:PYTHONUTF8 = '1'
    $env:PYTHONIOENCODING = 'utf-8'
    $env:FIREFLY_BOOT_REDIRECT = '1'
    # Windows PowerShell 5.1 cannot set a child-only environment on Start-Process.
    # Temporarily remove the harness overrides so only the server gets the filtered copy (#476).
    $harnessVariables = @(
        'PI_PACKAGE_DIR', 'PI_CODING_AGENT_DIR', 'PI_SESSION_FILE', 'PI_SESSION_ID',
        'PI_PROVIDER', 'PI_MODEL', 'PI_REASONING_LEVEL', 'BILLION_CONTEXT_NATIVE', 'BILLION_CONTEXT_PROXY'
    )
    $saved = @{}
    $previousPort = [Environment]::GetEnvironmentVariable('FIREFLY_PORT')
    try {
        $env:FIREFLY_PORT = [string]$Port
        foreach ($name in $harnessVariables) {
            $value = [Environment]::GetEnvironmentVariable($name)
            if ($null -ne $value) {
                $saved[$name] = $value
                [Environment]::SetEnvironmentVariable($name, [NullString]::Value)
            }
        }
        Start-Process -FilePath $py `
            -ArgumentList @('tools\run-server.py', '--restartable') `
            -WorkingDirectory $root `
            -WindowStyle Hidden `
            -RedirectStandardOutput $stdout `
            -RedirectStandardError $stderr | Out-Null
    } finally {
        if ($null -eq $previousPort) { Remove-Item Env:FIREFLY_PORT -ErrorAction SilentlyContinue }
        else { $env:FIREFLY_PORT = $previousPort }
        foreach ($name in $saved.Keys) {
            [Environment]::SetEnvironmentVariable($name, $saved[$name])
        }
    }
    Write-Host "[RESTART] Server starting via tools\run-server.py ... log: $stdout"
}

if ($StartOnly) {
    Start-FireflyServer
    return
}

Write-Host "=== Firefly Canvas restart ==="
Stop-FireflyServer
# #452: The new server process versions CSS/JS URLs in HTML responses.
Start-FireflyServer

# Reuse the existing wait + open-browser helper.
Start-Process -FilePath 'powershell.exe' `
    -ArgumentList @('-NoLogo', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', 'tools\wait-for-local-server.ps1') `
    -WorkingDirectory $root `
    -WindowStyle Hidden | Out-Null

Write-Host "Done. The browser will open at $uri once the server is ready."
