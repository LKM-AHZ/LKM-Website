# 查看 LKM 一键启动栈状态。
#
# 用法：
#   .\status.bat
#   powershell -ExecutionPolicy Bypass -File .\status.ps1
[CmdletBinding()]
param()

$RootDir = $PSScriptRoot
if ([string]::IsNullOrWhiteSpace($RootDir)) { $RootDir = (Get-Location).Path }
$StateFile = Join-Path $RootDir ".dev/run/stack.json"
$TaskName = "LKM-Stack"

function Test-Port {
    param([int]$Port)
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $async = $client.BeginConnect("127.0.0.1", $Port, $null, $null)
        if (-not $async.AsyncWaitHandle.WaitOne(800)) { return $false }
        $client.EndConnect($async)
        return $true
    } catch {
        return $false
    } finally {
        try { $client.Close() } catch { }
    }
}

if (-not (Test-Path -LiteralPath $StateFile)) {
    [Console]::WriteLine("[lkm] 栈未在运行。")
} else {
    try {
        $state = Get-Content -LiteralPath $StateFile -Raw -Encoding UTF8 | ConvertFrom-Json
        $supervisor = Get-Process -Id ([int]$state.supervisorPid) -ErrorAction SilentlyContinue
        [Console]::WriteLine("[lkm] 模式=" + $state.mode + " supervisor=" + $state.supervisorPid + " 运行中=" + ($null -ne $supervisor))
        foreach ($item in @($state.components)) {
            $process = Get-Process -Id ([int]$item.pid) -ErrorAction SilentlyContinue
            $alive = ($null -ne $process)
            $listening = $false
            if ([int]$item.port -gt 0) { $listening = Test-Port -Port ([int]$item.port) }
            $where = ""
            if ([int]$item.port -gt 0) { $where = ":" + $item.port + " 监听=" + $listening } else { $where = "(GUI)" }
            [Console]::WriteLine("  " + $item.name.PadRight(8) + " pid=" + $item.pid + " 存活=" + $alive + " " + $where + " 重启=" + $item.restarts)
        }
    } catch {
        [Console]::WriteLine("[lkm] 状态文件损坏。")
    }
}

try {
    $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction Stop
    [Console]::WriteLine("[lkm] 登录自启任务: " + $task.State)
} catch {
    [Console]::WriteLine("[lkm] 登录自启任务: 未注册")
}
exit 0
