# ============================================================
# LKM 一键启动 / 后台常驻监督脚本（Windows PowerShell 5.1+）
#
# 同时管理四个组件：
#   LKM-auth     :8001   认证服务
#   LKM-service  :8000   业务后端
#   gateway      :8002   本地网关（/api/v1/auth -> auth）
#   LKM-bot      :6185   社区机器人 / 面板 API
#   LKM-desktop          已构建的 Phientist.exe；没有构建产物时回退 flutter run
#
# 用法：
#   .\start.bat                 前台一键启动（关闭窗口会停止）
#   powershell -ExecutionPolicy Bypass -File .\start.ps1 -Mode back
#   .\start.bat -InstallAutostart  注册登录自启（后台隐藏运行）
#   .\stop.bat                  停止全部组件
#   .\status.bat                查看状态
#
# 长期运行建议用 -InstallAutostart：登录后由计划任务隐藏运行本脚本，
# 组件崩溃会自动重启；脚本自身异常退出时计划任务也会重试。
#
# 日志：.dev\logs\      状态：.dev\run\stack.json
# ============================================================

[CmdletBinding()]
param(
    [ValidateSet("all", "back", "bot", "desktop")]
    [string]$Mode = "all",
    [switch]$NoDesktop,
    [switch]$NoRestart,
    [switch]$DebugMode,
    [switch]$InstallAutostart,
    [switch]$UninstallAutostart,
    [int]$ReadyTimeoutSec = 300
)

$ErrorActionPreference = "Stop"

try {
    [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
    $OutputEncoding = [System.Text.Encoding]::UTF8
} catch { }

$RootDir = $PSScriptRoot
if ([string]::IsNullOrWhiteSpace($RootDir)) { $RootDir = (Get-Location).Path }
$ServiceDir = Join-Path $RootDir "LKM-service"
$AuthDir = Join-Path $RootDir "LKM-auth"
$BotDir = Join-Path $RootDir "LKM-bot"
$DesktopDir = Join-Path $RootDir "LKM-desktop"
$RunDir = Join-Path $RootDir ".dev/run"
$LogDir = Join-Path $RootDir ".dev/logs"
$StateFile = Join-Path $RunDir "stack.json"
$StopFlag = Join-Path $RunDir "stop.flag"
$StartLog = Join-Path $LogDir "start.log"
$TaskName = "LKM-Stack"

New-Item -ItemType Directory -Force -Path $RunDir, $LogDir | Out-Null

function Write-Log {
    param([string]$Message)
    $line = "[lkm] " + (Get-Date -Format "yyyy-MM-dd HH:mm:ss") + " " + $Message
    try { [Console]::WriteLine($line) } catch { }
    try { Add-Content -LiteralPath $StartLog -Value $line -Encoding UTF8 } catch { }
}

function Fail {
    param([string]$Message)
    Write-Log ("[error] " + $Message)
    exit 1
}

function Get-EnvFileValue {
    param([string]$Key)
    $file = Join-Path $ServiceDir ".env"
    if (-not (Test-Path -LiteralPath $file)) { return $null }
    $match = Select-String -Path $file -Pattern ("^" + [regex]::Escape($Key) + "=(.*)$") | Select-Object -Last 1
    if ($null -eq $match) { return $null }
    return $match.Matches[0].Groups[1].Value.Trim().Trim('"').Trim("'")
}

function Get-PortValue {
    param([string]$Name, [int]$Default)
    $value = [Environment]::GetEnvironmentVariable($Name)
    if ([string]::IsNullOrWhiteSpace($value)) { return $Default }
    $port = 0
    if (-not [int]::TryParse($value, [ref]$port) -or $port -lt 1 -or $port -gt 65535) {
        Fail "$Name 必须是 1-65535 的端口（当前: $value）"
    }
    return $port
}

function Test-TcpPort {
    param([string]$ComputerName, [int]$Port, [int]$TimeoutMs = 800)
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $async = $client.BeginConnect($ComputerName, $Port, $null, $null)
        if (-not $async.AsyncWaitHandle.WaitOne($TimeoutMs)) { return $false }
        $client.EndConnect($async)
        return $true
    } catch {
        return $false
    } finally {
        try { $client.Close() } catch { }
    }
}

function Get-ListeningPid {
    param([int]$Port)
    try {
        $conn = Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction Stop | Select-Object -First 1
        if ($null -ne $conn) { return [int]$conn.OwningProcess }
    } catch { }
    return $null
}

function Stop-ProcessTree {
    param([int]$ProcessId)
    if ($env:OS -eq "Windows_NT") {
        & taskkill.exe /PID $ProcessId /T /F 2>$null | Out-Null
        return
    }
    $children = & pgrep -P $ProcessId 2>$null
    foreach ($child in $children) {
        if ($child) { Stop-ProcessTree -ProcessId ([int]$child) }
    }
    Stop-Process -Id $ProcessId -Force -ErrorAction SilentlyContinue
}

function Rotate-Log {
    param([string]$Path)
    $limit = 5 * 1024 * 1024
    if (-not (Test-Path -LiteralPath $Path)) { return }
    $item = Get-Item -LiteralPath $Path -ErrorAction SilentlyContinue
    if ($null -eq $item -or $item.Length -lt $limit) { return }
    $old = $Path + ".1"
    if (Test-Path -LiteralPath $old) { Remove-Item -LiteralPath $old -Force -ErrorAction SilentlyContinue }
    Move-Item -LiteralPath $Path -Destination $old -Force -ErrorAction SilentlyContinue
}

function Read-State {
    if (-not (Test-Path -LiteralPath $StateFile)) { return $null }
    try { return Get-Content -LiteralPath $StateFile -Raw -Encoding UTF8 | ConvertFrom-Json } catch { return $null }
}

function Save-State {
    param([object]$State, [object[]]$Components)
    $items = @()
    foreach ($c in $Components) {
        if ($null -eq $c) { continue }
        $items += [pscustomobject]@{
            name = $c.Name
            pid = $c.Pid
            port = $c.Port
            startedAt = $c.StartedAt.ToString("o")
            restarts = $c.Restarts
            outLog = $c.OutLog
            errLog = $c.ErrLog
        }
    }
    $payload = [pscustomobject]@{
        supervisorPid = $State.SupervisorPid
        startedAt = $State.StartedAt.ToString("o")
        mode = $State.Mode
        ports = $State.Ports
        components = $items
    }
    $tmp = $StateFile + ".tmp"
    Set-Content -LiteralPath $tmp -Value ($payload | ConvertTo-Json -Depth 6) -Encoding UTF8
    Move-Item -LiteralPath $tmp -Destination $StateFile -Force
}

function Test-ProcessFromState {
    param([object]$Item)
    if ($null -eq $Item.pid) { return $false }
    $process = Get-Process -Id ([int]$Item.pid) -ErrorAction SilentlyContinue
    if ($null -eq $process) { return $false }
    try {
        return ([Math]::Abs(($process.StartTime - [datetime]$Item.startedAt).TotalSeconds) -lt 120)
    } catch {
        return $false
    }
}

function Test-StackRunning {
    $state = Read-State
    if ($null -eq $state) { return $false }
    return ($null -ne (Get-Process -Id ([int]$state.supervisorPid) -ErrorAction SilentlyContinue))
}

function Show-DesktopWindow {
    param([int]$ProcessId)
    try {
        if (-not ("LkmWindowHelper" -as [type])) {
            Add-Type -TypeDefinition @'
using System;
using System.Text;
using System.Runtime.InteropServices;
public class LkmWindowHelper {
    public delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);
    [DllImport("user32.dll")] public static extern bool EnumWindows(EnumWindowsProc cb, IntPtr lParam);
    [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint pid);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetWindowText(IntPtr hWnd, StringBuilder text, int count);
    [DllImport("user32.dll")] public static extern bool ShowWindowAsync(IntPtr hWnd, int nCmdShow);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr hWnd);
}
'@
        }
        $script:LkmDesktopPid = $ProcessId
        $script:LkmDesktopWindow = [IntPtr]::Zero
        $deadline = (Get-Date).AddSeconds(20)
        while ((Get-Date) -lt $deadline) {
            $script:LkmDesktopWindow = [IntPtr]::Zero
            $callback = [LkmWindowHelper+EnumWindowsProc]{
                param($hWnd, $lParam)
                $owner = 0
                [LkmWindowHelper]::GetWindowThreadProcessId($hWnd, [ref]$owner) | Out-Null
                if ($owner -eq $script:LkmDesktopPid) {
                    $buffer = New-Object System.Text.StringBuilder 256
                    [LkmWindowHelper]::GetWindowText($hWnd, $buffer, 256) | Out-Null
                    if ($buffer.ToString() -eq "理科迷") { $script:LkmDesktopWindow = $hWnd }
                }
                return $true
            }
            [LkmWindowHelper]::EnumWindows($callback, [IntPtr]::Zero) | Out-Null
            if ($script:LkmDesktopWindow -ne [IntPtr]::Zero) {
                if (-not [LkmWindowHelper]::IsWindowVisible($script:LkmDesktopWindow)) {
                    [LkmWindowHelper]::ShowWindowAsync($script:LkmDesktopWindow, 9) | Out-Null
                    Start-Sleep -Milliseconds 300
                }
                if ([LkmWindowHelper]::IsWindowVisible($script:LkmDesktopWindow)) {
                    Write-Log "桌面端窗口已显示"
                    return
                }
            }
            Start-Sleep -Milliseconds 500
        }
        Write-Log "[warn] 桌面端窗口 20 秒内未出现，可手动打开 Phientist.exe。"
    } catch {
        Write-Log ("[warn] 显示桌面端窗口失败: " + $_.Exception.Message)
    }
}

function Stop-AllComponents {
    param([object[]]$Components)
    foreach ($component in $Components) {
        if ($null -eq $component) { continue }
        if ($null -ne $component.Process -and -not $component.Process.HasExited) {
            Write-Log ("停止 " + $component.Name + " (pid " + $component.Pid + ")")
            Stop-ProcessTree -ProcessId $component.Pid
            try { $component.Process.WaitForExit(5000) | Out-Null } catch { }
        }
    }
}

function Clear-StaleState {
    $state = Read-State
    if ($null -eq $state) { return }
    if (Test-StackRunning) { return }
    Write-Log "发现残留状态，清理上次未退出的组件"
    foreach ($item in @($state.components)) {
        if (Test-ProcessFromState -Item $item) {
            Write-Log ("清理 " + $item.name + " (pid " + $item.pid + ")")
            Stop-ProcessTree -ProcessId ([int]$item.pid)
        }
    }
    Remove-Item -LiteralPath $StateFile -Force -ErrorAction SilentlyContinue
}

function Start-Component {
    param([object]$Spec)
    $outLog = Join-Path $LogDir ($Spec.Name + ".out.log")
    $errLog = Join-Path $LogDir ($Spec.Name + ".err.log")
    Rotate-Log $outLog
    Rotate-Log $errLog
    Write-Log ("启动 " + $Spec.Name + " ...")
    $startArgs = @{
        FilePath = $Spec.File
        WorkingDirectory = $Spec.WorkDir
        NoNewWindow = $true
        PassThru = $true
    }
    if ($Spec.Arguments -and $Spec.Arguments.Count -gt 0) {
        $startArgs["ArgumentList"] = $Spec.Arguments
    }
    if (-not $DebugMode) {
        $startArgs["RedirectStandardOutput"] = $outLog
        $startArgs["RedirectStandardError"] = $errLog
    }
    $process = Start-Process @startArgs
    return [pscustomobject]@{
        Name = $Spec.Name
        Port = $Spec.Port
        File = $Spec.File
        Arguments = $Spec.Arguments
        WorkDir = $Spec.WorkDir
        OutLog = $outLog
        ErrLog = $errLog
        Process = $process
        Pid = $process.Id
        StartedAt = (Get-Date)
        Restarts = 0
        BackoffSeconds = 5
    }
}

function Show-LogTail {
    param([string]$Path, [int]$Lines = 25)
    if (-not (Test-Path -LiteralPath $Path)) { return }
    Write-Log ("---- " + $Path + " ----")
    Get-Content -LiteralPath $Path -Tail $Lines -Encoding UTF8 -ErrorAction SilentlyContinue | ForEach-Object { Write-Log $_ }
    Write-Log "---- end ----"
}

function Wait-ComponentReady {
    param([object]$Component, [int]$TimeoutSec)
    if ($Component.Port -le 0) {
        Start-Sleep -Seconds 3
        return (-not $Component.Process.HasExited)
    }
    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    while ((Get-Date) -lt $deadline) {
        if ($Component.Process.HasExited) { return $false }
        if (Test-TcpPort "127.0.0.1" $Component.Port) { return $true }
        Start-Sleep -Milliseconds 500
    }
    return $false
}

function Wait-OrStop {
    param([int]$Seconds)
    for ($i = 0; $i -lt $Seconds; $i++) {
        if (Test-Path -LiteralPath $StopFlag) { return }
        Start-Sleep -Seconds 1
    }
}

function Get-ComponentSpecs {
    $backendPort = Get-PortValue "BACKEND_PORT" 8000
    $authPort = Get-PortValue "AUTH_PORT" 8001
    $gatewayPort = Get-PortValue "GATEWAY_PORT" 8002
    $botPort = Get-PortValue "BOT_PORT" 6185
    $uv = (Get-Command "uv" -ErrorAction SilentlyContinue).Source
    if ([string]::IsNullOrWhiteSpace($uv)) { $uv = "uv" }
    $servicePython = Join-Path $ServiceDir ".venv/Scripts/python.exe"
    if (-not (Test-Path -LiteralPath $servicePython)) { $servicePython = "python" }

    $specs = @()
    $includeBackend = ($Mode -eq "all" -or $Mode -eq "back")
    $includeBot = ($Mode -eq "all" -or $Mode -eq "back" -or $Mode -eq "bot")
    $includeDesktop = ($Mode -eq "all" -or $Mode -eq "desktop") -and (-not $NoDesktop)

    if ($includeBackend) {
        if ($DebugMode) {
            $specs += [pscustomobject]@{
                Name = "auth"; Port = $authPort; WorkDir = $ServiceDir
                File = $uv; Arguments = @("run", "uvicorn", "auth.main:app", "--reload", "--host", "127.0.0.1", "--port", "$authPort")
            }
            $specs += [pscustomobject]@{
                Name = "service"; Port = $backendPort; WorkDir = $ServiceDir
                File = $uv; Arguments = @("run", "uvicorn", "main:app", "--reload", "--host", "127.0.0.1", "--port", "$backendPort")
            }
        } else {
            $specs += [pscustomobject]@{
                Name = "auth"; Port = $authPort; WorkDir = $ServiceDir
                File = $uv; Arguments = @("run", "python", "-m", "auth.main")
            }
            $specs += [pscustomobject]@{
                Name = "service"; Port = $backendPort; WorkDir = $ServiceDir
                File = $uv; Arguments = @("run", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", "$backendPort")
            }
        }
        $specs += [pscustomobject]@{
            Name = "gateway"; Port = $gatewayPort; WorkDir = $RootDir
            File = $servicePython
            Arguments = @((Join-Path $RootDir "scripts/dev_gateway.py"), "--listen", "$gatewayPort", "--backend-port", "$backendPort", "--auth-port", "$authPort")
        }
    }
    if ($includeBot) {
        $specs += [pscustomobject]@{
            Name = "bot"; Port = $botPort; WorkDir = $BotDir
            File = $uv; Arguments = @("run", "python", "main.py")
        }
    }
    if ($includeDesktop) {
        $desktopExe = Join-Path $DesktopDir "build/windows/x64/runner/Release/Phientist.exe"
        if (Test-Path -LiteralPath $desktopExe) {
            Write-Log ("使用已构建桌面端: " + $desktopExe)
            $specs += [pscustomobject]@{
                Name = "desktop"; Port = 0; WorkDir = (Split-Path $desktopExe)
                File = $desktopExe; Arguments = @()
            }
        } else {
            $flutter = Get-Command "flutter" -ErrorAction SilentlyContinue
            if ($null -eq $flutter) {
                if ($Mode -eq "desktop") { Fail "未找到已构建的 Phientist.exe，也未找到 flutter，无法启动桌面端。" }
                Write-Log "未检测到已构建桌面端或 flutter，桌面端本次跳过。"
            } else {
                $device = "windows"
                if (-not [string]::IsNullOrWhiteSpace($env:DESKTOP_DEVICE)) { $device = $env:DESKTOP_DEVICE }
                elseif ($env:OS -ne "Windows_NT") {
                    $uname = & uname -s 2>$null
                    if ($uname -eq "Darwin") { $device = "macos" } else { $device = "linux" }
                }
                $flutterArgs = @("/c", "flutter", "run", "-d", $device, "--dart-define=LKM_SERVER_URL=http://127.0.0.1:$gatewayPort")
                $distApi = [Environment]::GetEnvironmentVariable("DISTRIBUTION_API_BASE_URL")
                $distProduct = [Environment]::GetEnvironmentVariable("DISTRIBUTION_PRODUCT_ID")
                if (-not [string]::IsNullOrEmpty($distApi)) { $flutterArgs += "--dart-define=DISTRIBUTION_API_BASE_URL=$distApi" }
                if (-not [string]::IsNullOrEmpty($distProduct)) { $flutterArgs += "--dart-define=DISTRIBUTION_PRODUCT_ID=$distProduct" }
                $specs += [pscustomobject]@{
                    Name = "desktop"; Port = 0; WorkDir = $DesktopDir
                    File = "cmd.exe"; Arguments = $flutterArgs
                }
            }
        }
    }

    return [pscustomobject]@{
        Ports = @{ backend = $backendPort; auth = $authPort; gateway = $gatewayPort; bot = $botPort }
        Specs = $specs
    }
}

function Register-Autostart {
    $powershellExe = (Get-Process -Id $PID).Path
    if ([string]::IsNullOrWhiteSpace($powershellExe)) { $powershellExe = "powershell.exe" }
    $scriptPath = Join-Path $RootDir "start.ps1"
    $arguments = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$scriptPath`" -Mode all"
    if ($NoDesktop) { $arguments += " -NoDesktop" }
    try {
        $action = New-ScheduledTaskAction -Execute $powershellExe -Argument $arguments
        $trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
        $principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
        $settings = New-ScheduledTaskSettingsSet `
            -AllowStartIfOnBatteries `
            -DontStopIfGoingOnBatteries `
            -StartWhenAvailable `
            -MultipleInstances IgnoreNew `
            -RestartCount 3 `
            -RestartInterval (New-TimeSpan -Minutes 1) `
            -ExecutionTimeLimit ([TimeSpan]::Zero)
        Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Description "登录时自动启动 LKM 四组件栈" -Force | Out-Null
        Write-Log ("已注册登录自启计划任务: " + $TaskName)
        Write-Log "下次登录会自动在后台启动；也可运行 .\start.bat 立即启动。"
    } catch {
        Write-Log ("[warn] 注册计划任务失败: " + $_.Exception.Message)
        Write-Log "[warn] 可尝试以当前用户重新运行: powershell -ExecutionPolicy Bypass -File .\start.ps1 -InstallAutostart"
    }
}

function Remove-Autostart {
    try {
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction Stop
        Write-Log ("已移除登录自启计划任务: " + $TaskName)
    } catch {
        Write-Log ("[warn] 未移除计划任务: " + $_.Exception.Message)
    }
}

# ---------- 自启开关 ----------
if ($UninstallAutostart) {
    Remove-Autostart
    exit 0
}
if ($InstallAutostart) {
    Register-Autostart
    exit 0
}

# ---------- 已运行检查 ----------
if (Test-StackRunning) {
    Write-Log "栈已在运行，无需重复启动。用 .\status.bat 查看，.\stop.bat 停止。"
    exit 0
}
Clear-StaleState
if (Test-Path -LiteralPath $StopFlag) { Remove-Item -LiteralPath $StopFlag -Force -ErrorAction SilentlyContinue }

# ---------- 前置检查 ----------
if ($Mode -ne "desktop") {
    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) { Fail "未找到 uv，请先安装并加入 PATH。" }
    if (-not (Test-Path -LiteralPath (Join-Path $ServiceDir "pyproject.toml"))) { Fail "LKM-service 未初始化: $ServiceDir" }
    if (-not (Test-Path -LiteralPath (Join-Path $AuthDir "auth/main.py"))) { Fail "LKM-auth 未初始化: $AuthDir" }
    if (-not (Test-Path -LiteralPath (Join-Path $BotDir "main.py"))) { Fail "LKM-bot 未初始化: $BotDir" }
}
if ($Mode -eq "desktop") {
    $desktopExe = Join-Path $DesktopDir "build/windows/x64/runner/Release/Phientist.exe"
    if (-not (Test-Path -LiteralPath $desktopExe) -and -not (Get-Command flutter -ErrorAction SilentlyContinue)) {
        Fail "未找到已构建的 Phientist.exe，也未找到 flutter，无法启动桌面端。"
    }
}

$config = Get-ComponentSpecs
if ($config.Specs.Count -eq 0) { Fail ("模式 " + $Mode + " 没有可启动的组件。") }

# ---------- 端口 ----------
foreach ($spec in $config.Specs) {
    if ($spec.Port -le 0) { continue }
    if (Test-TcpPort "127.0.0.1" $spec.Port) {
        $owner = Get-ListeningPid -Port $spec.Port
        $suffix = ""
        if ($owner) { $suffix = "（pid $owner）" }
        Fail ("端口 " + $spec.Port + " 已被占用" + $suffix + "，请先停止占用进程或运行 .\\stop.bat。")
    }
}

# ---------- 数据库 ----------
if ($Mode -ne "desktop") {
    $dbHost = Get-EnvFileValue "LKM_DB_HOST"
    if ([string]::IsNullOrWhiteSpace($dbHost)) { $dbHost = $env:LKM_DB_HOST }
    if ([string]::IsNullOrWhiteSpace($dbHost) -or $dbHost -in @("localhost", "127.0.0.1", "::1")) {
        $dbPortText = Get-EnvFileValue "LKM_DB_PORT"
        $dbPort = 5432
        if (-not [string]::IsNullOrWhiteSpace($dbPortText)) { [int]::TryParse($dbPortText, [ref]$dbPort) | Out-Null }
        if (Test-TcpPort "127.0.0.1" $dbPort) {
            Write-Log ("PostgreSQL 已在运行 (:" + $dbPort + ")，跳过启动。")
        } elseif ($env:OS -eq "Windows_NT") {
            $dbScript = Join-Path $RootDir "dev-db.ps1"
            if (Test-Path -LiteralPath $dbScript) {
                Write-Log "启动本地 PostgreSQL ..."
                & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $dbScript
                if ($LASTEXITCODE -ne 0) { Fail "本地 PostgreSQL 启动失败。" }
            } else {
                Write-Log "[warn] 未找到 dev-db.ps1，假定 PostgreSQL 已在运行。"
            }
        } elseif (Get-Command bash -ErrorAction SilentlyContinue) {
            $dbScript = Join-Path $RootDir "scripts/start_dev_db.sh"
            if (Test-Path -LiteralPath $dbScript) {
                Write-Log "启动本地 PostgreSQL ..."
                & bash $dbScript
                if ($LASTEXITCODE -ne 0) { Fail "本地 PostgreSQL 启动失败。" }
            }
        }
    }
}

# ---------- 环境变量 ----------
$env:PYTHONPATH = $AuthDir + $(if ($env:PYTHONPATH) { [IO.Path]::PathSeparator + $env:PYTHONPATH } else { "" })

if ($Mode -ne "desktop") {
    Write-Log "准备开发密钥（只补缺失项） ..."
    Push-Location $ServiceDir
    try {
        $secretJson = (& uv run python (Join-Path $RootDir "scripts/prepare_dev_secrets.py") --json) -join "`n"
        $secretStatus = $LASTEXITCODE
    } finally {
        Pop-Location
    }
    if ($secretStatus -ne 0) { Fail "prepare_dev_secrets.py 失败。" }
    if (-not [string]::IsNullOrWhiteSpace($secretJson)) {
        $secrets = $secretJson | ConvertFrom-Json
        foreach ($name in $secrets.PSObject.Properties.Name) {
            [Environment]::SetEnvironmentVariable($name, [string]$secrets.$name, "Process")
        }
    }

    $authPort = $config.Ports.auth
    $gatewayPort = $config.Ports.gateway
    $backendPort = $config.Ports.backend
    $botPort = $config.Ports.bot

    if ([string]::IsNullOrWhiteSpace($env:LKM_AUTH_HTTP_URL)) { $env:LKM_AUTH_HTTP_URL = "http://127.0.0.1:$authPort" }
    if ([string]::IsNullOrWhiteSpace($env:LKM_AUTH_HTTP_TOKEN)) { $env:LKM_AUTH_HTTP_TOKEN = "dev-internal-auth-token-change-me-32chars" }
    if ([string]::IsNullOrWhiteSpace($env:LKM_CORS_ORIGINS)) {
        $env:LKM_CORS_ORIGINS = "http://localhost:8080,http://127.0.0.1:8080,http://localhost:8081,http://127.0.0.1:8081"
    }
    $env:BOT_DASHBOARD_HOST = "127.0.0.1"
    $env:BOT_DASHBOARD_PORT = "$botPort"
    $env:LKM_SERVICE_BASE_URL = "http://127.0.0.1:$backendPort"
    $env:LKM_AUTH_BASE_URL = "http://127.0.0.1:$authPort"
    $env:LKM_AUTH_INTERNAL_TOKEN = $env:LKM_AUTH_HTTP_TOKEN
    $env:LKM_INTERNAL_TOKEN = $env:LKM_AUTH_HTTP_TOKEN
    $env:LKM_BOT_INTERNAL_TOKEN = $env:LKM_AUTH_HTTP_TOKEN

    # ---------- 依赖 / schema ----------
    if (-not (Test-Path -LiteralPath (Join-Path $ServiceDir ".venv"))) {
        Write-Log "安装后端依赖（uv sync） ..."
        Push-Location $ServiceDir
        try { & uv sync } finally { Pop-Location }
        if ($LASTEXITCODE -ne 0) { Fail "后端依赖安装失败。" }
    }
    if (-not (Test-Path -LiteralPath (Join-Path $BotDir ".venv"))) {
        Write-Log "安装 BOT 依赖（uv sync） ..."
        Push-Location $BotDir
        try { & uv sync } finally { Pop-Location }
        if ($LASTEXITCODE -ne 0) { Fail "BOT 依赖安装失败。" }
    }

    Write-Log "检查 PostgreSQL 连接 ..."
    $dbOk = $false
    for ($attempt = 1; $attempt -le 3; $attempt++) {
        Push-Location $ServiceDir
        try { & uv run python (Join-Path $RootDir "scripts/check_dev_db.py"); $status = $LASTEXITCODE } finally { Pop-Location }
        if ($status -eq 0) { $dbOk = $true; break }
        Start-Sleep -Seconds 2
    }
    if (-not $dbOk) { Fail "PostgreSQL 不可达，请检查 LKM-service/.env。" }

    Write-Log "准备业务库 / 认证库 schema ..."
    Push-Location $ServiceDir
    try { & uv run python (Join-Path $RootDir "scripts/prepare_dev_db.py"); $status = $LASTEXITCODE } finally { Pop-Location }
    if ($status -ne 0) { Fail "prepare_dev_db.py 失败。" }
}

# ---------- 桌面端依赖 ----------
$desktopReady = $false
if ($config.Specs | Where-Object { $_.Name -eq "desktop" }) {
    $desktopExe = Join-Path $DesktopDir "build/windows/x64/runner/Release/Phientist.exe"
    if (Test-Path -LiteralPath $desktopExe) {
        $desktopReady = $true
    } else {
        $flutter = Get-Command flutter -ErrorAction SilentlyContinue
        if ($null -ne $flutter) {
            $desktopReady = $true
            $dartTool = Join-Path $DesktopDir ".dart_tool/package_config.json"
            if (-not (Test-Path -LiteralPath $dartTool)) {
                Write-Log "安装桌面端依赖（flutter pub get） ..."
                Push-Location $DesktopDir
                try { & flutter pub get } finally { Pop-Location }
                if ($LASTEXITCODE -ne 0) {
                    Write-Log "[warn] flutter pub get 失败，桌面端本次跳过。"
                    $desktopReady = $false
                }
            }
            if ($desktopReady) {
                $webfModules = Join-Path $DesktopDir "webf/node_modules"
                if (-not (Test-Path -LiteralPath $webfModules)) {
                    Write-Log "安装 webf 依赖（pnpm） ..."
                    Push-Location $DesktopDir
                    try { & pnpm --dir webf install --frozen-lockfile --ignore-scripts } finally { Pop-Location }
                    if ($LASTEXITCODE -ne 0) {
                        Write-Log "[warn] webf 依赖安装失败，桌面端本次跳过。"
                        $desktopReady = $false
                    }
                }
            }
            if ($desktopReady) {
                $webfAssets = Join-Path $DesktopDir "assets/webf"
                if (-not (Test-Path -LiteralPath $webfAssets)) {
                    Write-Log "构建 webf 资源（pnpm build） ..."
                    Push-Location $DesktopDir
                    try { & pnpm --dir webf build } finally { Pop-Location }
                    if ($LASTEXITCODE -ne 0) {
                        Write-Log "[warn] webf 构建失败，桌面端本次跳过。"
                        $desktopReady = $false
                    }
                }
            }
        }
    }
    if (-not $desktopReady) {
        $config.Specs = @($config.Specs | Where-Object { $_.Name -ne "desktop" })
    }
}

# ---------- 启动 ----------
$state = [pscustomobject]@{
    SupervisorPid = $PID
    StartedAt = (Get-Date)
    Mode = $Mode
    Ports = $config.Ports
}
$components = @()
$exitCode = 0

try {
    foreach ($spec in $config.Specs) {
        $component = Start-Component -Spec $spec
        $components += $component
        Save-State -State $state -Components $components
        $timeout = 180
        if ($component.Name -eq "bot") { $timeout = 300 }
        if ($component.Name -eq "desktop") { $timeout = 30 }
        if (-not (Wait-ComponentReady -Component $component -TimeoutSec $timeout)) {
            Show-LogTail $component.ErrLog 30
            throw ("组件 " + $component.Name + " 未能在 " + $timeout + " 秒内就绪（端口 " + $component.Port + "）。")
        }
        Write-Log ("就绪: " + $component.Name + " (pid " + $component.Pid + ", 端口 " + $component.Port + ")")
        if ($component.Name -eq "desktop") { Show-DesktopWindow -ProcessId $component.Pid }
    }

    Write-Log ""
    if ($DebugMode) { Write-Log "调试模式：组件日志直接输出到当前窗口，service/auth 已开启 --reload。" }
    Write-Log "LKM 栈已启动，组件退出会自动重启。按 Ctrl+C 或运行 .\\stop.bat 停止。"
    Write-Log ("  后端      http://127.0.0.1:" + $config.Ports.backend + "/docs")
    Write-Log ("  AUTH      http://127.0.0.1:" + $config.Ports.auth + "/liveness")
    Write-Log ("  网关      http://127.0.0.1:" + $config.Ports.gateway)
    Write-Log ("  BOT       http://127.0.0.1:" + $config.Ports.bot)
    if ($desktopReady) { Write-Log "  桌面端    Flutter 窗口" }
    Write-Log ("  日志      " + $LogDir)
    Write-Log ""

    while ($true) {
        if (Test-Path -LiteralPath $StopFlag) {
            Write-Log "收到停止信号。"
            break
        }
        for ($i = 0; $i -lt $components.Count; $i++) {
            $component = $components[$i]
            if ($null -eq $component -or $null -eq $component.Process) { continue }
            if (-not $component.Process.HasExited) { continue }

            $code = $component.Process.ExitCode
            $uptime = ((Get-Date) - $component.StartedAt).TotalSeconds
            Write-Log ("组件 " + $component.Name + " 退出，exit=" + $code + "，运行 " + [int]$uptime + "s")
            if ($component.Name -eq "desktop" -and $code -eq 0) {
                Write-Log "桌面端已正常关闭，不再自动重启（后端与 bot 继续运行）。"
                $component.Process = $null
                Save-State -State $state -Components $components
                continue
            }
            if ($NoRestart) {
                Show-LogTail $component.ErrLog 30
                throw ("组件 " + $component.Name + " 已退出（-NoRestart）。")
            }
            if ($uptime -gt 60) { $component.BackoffSeconds = 5 }
            $sleep = [int]$component.BackoffSeconds
            Write-Log ("将在 " + $sleep + " 秒后重启 " + $component.Name)
            Wait-OrStop -Seconds $sleep
            if (Test-Path -LiteralPath $StopFlag) { break }

            $spec = $config.Specs | Where-Object { $_.Name -eq $component.Name } | Select-Object -First 1
            if ($null -eq $spec) { throw ("找不到组件配置: " + $component.Name) }
            $newComponent = Start-Component -Spec $spec
            $newComponent.Restarts = $component.Restarts + 1
            $newComponent.BackoffSeconds = [Math]::Min($component.BackoffSeconds * 2, 60)
            $components[$i] = $newComponent
            Save-State -State $state -Components $components
            if (-not (Wait-ComponentReady -Component $newComponent -TimeoutSec 180)) {
                Show-LogTail $newComponent.ErrLog 20
                Write-Log ("[warn] " + $newComponent.Name + " 重启后未就绪，将继续重试。")
            } else {
                Write-Log ("已重启: " + $newComponent.Name + " (pid " + $newComponent.Pid + ")")
                if ($newComponent.Name -eq "desktop") { Show-DesktopWindow -ProcessId $newComponent.Pid }
            }
        }
        Start-Sleep -Seconds 2
    }
} catch {
    Write-Log ("[error] " + $_.Exception.Message)
    $exitCode = 1
} finally {
    Stop-AllComponents -Components $components
    if (Test-Path -LiteralPath $StopFlag) { Remove-Item -LiteralPath $StopFlag -Force -ErrorAction SilentlyContinue }
    if (Test-Path -LiteralPath $StateFile) { Remove-Item -LiteralPath $StateFile -Force -ErrorAction SilentlyContinue }
    Write-Log "LKM 栈已停止。"
}
exit $exitCode
