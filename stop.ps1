# 停止 LKM 一键启动栈。
#
# 用法：
#   .\stop.bat
#   powershell -ExecutionPolicy Bypass -File .\stop.ps1
[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
$RootDir = $PSScriptRoot
if ([string]::IsNullOrWhiteSpace($RootDir)) { $RootDir = (Get-Location).Path }
$RunDir = Join-Path $RootDir ".dev/run"
$LogDir = Join-Path $RootDir ".dev/logs"
$StateFile = Join-Path $RunDir "stack.json"
$StopFlag = Join-Path $RunDir "stop.flag"
$TaskName = "LKM-Stack"

New-Item -ItemType Directory -Force -Path $RunDir, $LogDir | Out-Null

function Write-StopLog {
    param([string]$Message)
    $line = "[lkm] " + (Get-Date -Format "yyyy-MM-dd HH:mm:ss") + " " + $Message
    try { [Console]::WriteLine($line) } catch { }
    try { Add-Content -LiteralPath (Join-Path $LogDir "stop.log") -Value $line -Encoding UTF8 } catch { }
}

function Stop-Tree {
    param([int]$Id)
    if ($env:OS -eq "Windows_NT") {
        & taskkill.exe /PID $Id /T /F 2>$null | Out-Null
        return
    }
    $children = & pgrep -P $Id 2>$null
    foreach ($child in $children) {
        if ($child) { Stop-Tree -Id ([int]$child) }
    }
    Stop-Process -Id $Id -Force -ErrorAction SilentlyContinue
}

if (-not (Test-Path -LiteralPath $StateFile)) {
    Write-StopLog "栈未在运行（没有状态文件）。"
    exit 0
}

try {
    $state = Get-Content -LiteralPath $StateFile -Raw -Encoding UTF8 | ConvertFrom-Json
} catch {
    Write-StopLog "[warn] 状态文件损坏，将直接清理。"
    Remove-Item -LiteralPath $StateFile -Force -ErrorAction SilentlyContinue
    exit 0
}

$supervisorPid = [int]$state.supervisorPid
Write-StopLog "正在停止（supervisor pid $supervisorPid）..."
Set-Content -LiteralPath $StopFlag -Value "stop" -Encoding ASCII

$deadline = (Get-Date).AddSeconds(25)
while ((Get-Date) -lt $deadline) {
    if ($null -eq (Get-Process -Id $supervisorPid -ErrorAction SilentlyContinue)) { break }
    Start-Sleep -Milliseconds 500
}

# 如果它是计划任务启动的，先让任务正常结束，避免“失败自动重启”。
try {
    $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction Stop
    if ($task.State -eq "Running") {
        Write-StopLog "结束计划任务实例 ..."
        Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    }
} catch { }

if ($null -ne (Get-Process -Id $supervisorPid -ErrorAction SilentlyContinue)) {
    Write-StopLog "supervisor 未在时限内退出，强制结束进程树 $supervisorPid"
    Stop-Tree -Id $supervisorPid
}

foreach ($item in @($state.components)) {
    if ($null -eq $item.pid) { continue }
    $process = Get-Process -Id ([int]$item.pid) -ErrorAction SilentlyContinue
    if ($null -eq $process) { continue }
    try {
        $expected = [datetime]$item.startedAt
        if ([Math]::Abs(($process.StartTime - $expected).TotalSeconds) -lt 120) {
            Write-StopLog ("清理残留 " + $item.name + " (pid " + $item.pid + ")")
            Stop-Tree -Id ([int]$item.pid)
        }
    } catch { }
}

Remove-Item -LiteralPath $StopFlag -Force -ErrorAction SilentlyContinue
Remove-Item -LiteralPath $StateFile -Force -ErrorAction SilentlyContinue
Write-StopLog "LKM 栈已停止。"
exit 0
