# ============================================================
#  LKM 后端开发服务器启动脚本
#
#  用法:
#    pwsh ./dev.ps1                 # 启动 AUTH(:8001)、业务后端(:8000) 与桌面端(flutter run)
#    pwsh ./dev.ps1 all             # 同上
#    pwsh ./dev.ps1 back            # 只启动 AUTH 与业务后端
#    pwsh ./dev.ps1 desktop         # 只启动桌面端 (也可写 桌面/桌面端)
#    pwsh ./dev.ps1 --no-run        # 仅安装依赖
#    pwsh ./dev.ps1 back --no-run   # 仅安装后端依赖
#    pwsh ./dev.ps1 --help          # 显示用法
#
#  Windows 上受执行策略限制时:
#    powershell -NoProfile -ExecutionPolicy Bypass -File .\dev.ps1 back
#
#  兼容性约定:
#    - 只用 PS5.1 也能解析的语法 (不用 ?: / ?? / -Parallel), 否则 Windows 自带的 5.1 跑不起来;
#    - 路径一律用 Join-Path/Split-Path 组合, 不硬编码 \ 或 /, 以适配 Linux/macOS;
#    - 本文件须以 UTF-8 带 BOM 保存, 否则 PS5.1 下中文会乱码。
# ============================================================

try {
    # 输出被重定向(管道/CI)时设置控制台编码可能失败, 不应因此挡住启动
    [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
    $OutputEncoding = [System.Text.Encoding]::UTF8
} catch {
}

$RootDir    = $PSScriptRoot
if ([string]::IsNullOrWhiteSpace($RootDir)) { $RootDir = (Get-Location).Path }
$BackDir    = Join-Path $RootDir "LKM-service"
$AuthDir    = Join-Path $RootDir "LKM-auth"
$DeskDir    = Join-Path $RootDir "LKM-desktop"
$ScriptsDir = Join-Path $RootDir "scripts"

# core/auth 已拆到独立仓 LKM-auth：按 sibling 布局把源码树注入 import 路径。
$env:PYTHONPATH = $AuthDir + $(if ($env:PYTHONPATH) { [IO.Path]::PathSeparator + $env:PYTHONPATH } else { "" })

function Write-Log {
    # 用 [Console] 直接写终端, 即使被管道/重定向捕获也可见(Write-Host 不会进管道)。
    param([string]$Msg)
    [Console]::WriteLine("[lkm] " + $Msg)
}

function Write-Hint {
    # 错误下方的修复建议; 写 stderr, 不干扰依赖命令的 stdout / 管道捕获。
    param([string]$Msg)
    [Console]::Error.WriteLine("[lkm:hint] " + $Msg)
}

function Get-EnvFileValue {
    # 读取根 .env 的键值; 不 source, 环境变量优先由调用方处理。
    param([string]$Key)
    $file = Join-Path $RootDir ".env"
    if (-not (Test-Path -LiteralPath $file)) { return $null }
    $match = Select-String -Path $file -Pattern ("^" + [regex]::Escape($Key) + "=(.*)$") | Select-Object -Last 1
    if ($null -eq $match) { return $null }
    return $match.Matches[0].Groups[1].Value.Trim().Trim('"').Trim("'")
}

function Show-Usage {
    [Console]::WriteLine("用法: dev.ps1 [模式] [--no-run]")
    [Console]::WriteLine("")
    [Console]::WriteLine("  模式: all (默认) | back | desktop, 也可写 后端 / 桌面 / 桌面端")
    [Console]::WriteLine("")
    [Console]::WriteLine("  dev.ps1                 # 启动 AUTH (:8001)、后端 (:8000) 与桌面端")
    [Console]::WriteLine("  dev.ps1 all             # 同上")
    [Console]::WriteLine("  dev.ps1 back            # 只启动 AUTH 与后端")
    [Console]::WriteLine("  dev.ps1 desktop         # 只启动桌面端")
    [Console]::WriteLine("  dev.ps1 --no-run        # 仅安装依赖")
    [Console]::WriteLine("  dev.ps1 back --no-run   # 仅安装后端依赖")
    [Console]::WriteLine("")
    [Console]::WriteLine("  旧写法 -Mode back -NoRun 仍然可用。")
}

function Exit-UsageError {
    param([string]$Message)
    [Console]::Error.WriteLine("[lkm:error] " + $Message)
    [Console]::Error.WriteLine("用法: dev.ps1 [all|back|desktop|后端|桌面] [--no-run] [--help]")
    exit 2
}

function ConvertTo-Mode {
    # 位置参数与 -Mode 取值共用; 未知取值返回 $null。
    param([string]$Value)
    switch ($Value.ToLowerInvariant()) {
        "all"     { return "all" }
        "back"    { return "back" }
        "后端"    { return "back" }
        "desktop" { return "desktop" }
        "桌面"    { return "desktop" }
        "桌面端"  { return "desktop" }
        default   { return $null }
    }
}

function Get-DesktopDevice {
    # 按平台选 flutter 设备; 可用 DESKTOP_DEVICE 覆盖 (如 android / ohos)。
    if (-not [string]::IsNullOrWhiteSpace($env:DESKTOP_DEVICE)) { return $env:DESKTOP_DEVICE }
    if ($env:OS -eq "Windows_NT") { return "windows" }
    $uname = & uname -s 2>$null
    if ($uname -eq "Darwin") { return "macos" }
    return "linux"
}

function Require-Command {
    param([string]$Name)
    if (Get-Command $Name -ErrorAction SilentlyContinue) { return }
    [Console]::Error.WriteLine("[lkm:error] 未找到命令 '$Name'。")
    switch ($Name.ToLowerInvariant()) {
        "node" {
            Write-Hint "安装 Node.js 18+，并确保其安装目录在 PATH 中。"
            Write-Hint 'nvm 用户：Windows 先 nvm use；Linux/macOS 在 shell 中 source "$HOME/.nvm/nvm.sh"。'
        }
        "pnpm" { Write-Hint "安装 pnpm：npm install -g pnpm（或 corepack enable）。" }
        "flutter" { Write-Hint "需要 Flutter OHOS 定制版，并确保 flutter 在 PATH 中。" }
        "uv" {
            Write-Hint "Windows：winget install astral-sh.uv（或 irm https://astral.sh/uv/install.ps1 | iex）。"
            Write-Hint "Linux/macOS：curl -LsSf https://astral.sh/uv/install.sh | sh。"
        }
        "python" { Write-Hint "请安装 Python 3.12+，并确保 python 命令在 PATH 中。" }
        default { Write-Hint "请安装 '$Name' 后重试。" }
    }
    exit 1
}

function Get-PythonCommand {
    # Windows 通常提供 python, Linux/macOS 常只有 python3。
    foreach ($name in @("python", "python3")) {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue
        if ($null -ne $cmd) { return $cmd.Source }
    }
    return $null
}

function Get-Port {
    param([string]$Name, [int]$Default)
    $value = [Environment]::GetEnvironmentVariable($Name)
    if ([string]::IsNullOrWhiteSpace($value)) { return $Default }
    $port = 0
    if (-not [int]::TryParse($value, [ref]$port) -or $port -lt 1 -or $port -gt 65535) {
        [Console]::Error.WriteLine("[lkm:error] $Name 必须是 1–65535 之间的端口号（当前: $value）。")
        exit 2
    }
    return $port
}

function Install-Back {
    Write-Log "安装后端依赖 (uv sync) ..."
    [Console]::WriteLine("")
    Push-Location $BackDir
    try { & uv sync } finally { Pop-Location }
    if ($LASTEXITCODE -ne 0) {
        [Console]::Error.WriteLine("[lkm:error] 后端依赖安装失败 (uv sync)。")
        Write-Hint "请检查网络与 LKM-service/pyproject.toml，修复后重试。"
        exit 1
    }
}

function Prepare-OhosDart {
    # OH-Flutter 3.50 Linux x64 Dart SDK 要求 sqrtf@GLIBC_2.43；旧宿主需放宽。
    if ($env:OS -eq "Windows_NT") { return }
    $uname = & uname -s 2>$null
    if ($uname -ne "Linux") { return }
    # OH-Flutter 3.50 在找不到 HarmonyOS SDK 时会让 flutter pub get 退出非零，
    # 即使依赖已解析成功；这里按 env-ohos.sh 的默认位置补齐关键变量。
    if ([string]::IsNullOrWhiteSpace($env:DEVECO_SDK_HOME)) {
        $ohosHome = if ($env:LKM_HARMONYOS_HOME) { $env:LKM_HARMONYOS_HOME } else { Join-Path $HOME "harmonyos/command-line-tools" }
        $sdk = Join-Path $ohosHome "sdk"
        if (Test-Path (Join-Path $sdk "default/sdk-pkg.json")) {
            $env:LKM_HARMONYOS_HOME = $ohosHome
            $env:DEVECO_SDK_HOME = $sdk
            $env:DEVECO_NODE_HOME = Join-Path $ohosHome "tool/node"
            $env:OHOS_NDK_HOME = Join-Path $sdk "default/openharmony/native"
            foreach ($dir in @(
                (Join-Path $env:DEVECO_NODE_HOME "bin"),
                (Join-Path $sdk "default/openharmony/toolchains"),
                (Join-Path $ohosHome "bin"),
                (Join-Path $HOME ".cargo/bin")
            )) {
                if ((Test-Path $dir) -and ($env:PATH -notlike "*$dir*")) {
                    $env:PATH = "$dir$([IO.Path]::PathSeparator)$env:PATH"
                }
            }
        }
    }
    $python = Get-PythonCommand
    if ($null -eq $python) {
        Write-Hint "未找到 python，无法应用 Dart SDK glibc 兼容补丁（Linux 桌面构建可能失败）。"
        return
    }
    $flutterBin = (& readlink -f (Get-Command flutter).Source).Trim()
    $flutterRoot = Split-Path (Split-Path $flutterBin -Parent) -Parent
    $dart = Join-Path $flutterRoot "bin/cache/dart-sdk/bin/dart"
    if (-not (Test-Path $dart)) {
        Write-Log "首次启动 Flutter，下载定制 Dart SDK ..."
        & flutter --version *> $null
    }
    & $python (Join-Path $DeskDir "buildtools/ohos/patch-ohos-dart-glibc.py") $flutterRoot
    if ($LASTEXITCODE -ne 0) {
        [Console]::Error.WriteLine("[lkm:error] Dart SDK glibc 兼容补丁失败。")
        exit 1
    }
    & $python (Join-Path $DeskDir "buildtools/ohos/patch-ohos-dart-sdk-hash.py") $flutterRoot
    if ($LASTEXITCODE -ne 0) {
        [Console]::Error.WriteLine("[lkm:error] Dart SDK hash 兼容补丁失败。")
        exit 1
    }
}

function Install-Desk {
    Prepare-OhosDart
    Write-Log "安装桌面端依赖 (flutter pub get) ..."
    [Console]::WriteLine("")
    Push-Location $DeskDir
    try { & flutter pub get } finally { Pop-Location }
    if ($LASTEXITCODE -ne 0) {
        [Console]::Error.WriteLine("[lkm:error] 桌面端依赖安装失败 (flutter pub get)。")
        Write-Hint "若上方出现 'No Hmos SDK found'，说明 Flutter OHOS 定制版找不到鸿蒙 SDK。"
        Write-Hint "加载项目工具链后重试：在 LKM-desktop 下执行 buildtools 中对应的环境脚本。"
        Write-Hint "或设置 DEVECO_SDK_HOME 指向 HarmonyOS SDK 根目录（含 default/sdk-pkg.json）。"
        exit 1
    }
    Write-Log "安装 webf 依赖 (pnpm install) ..."
    Push-Location $DeskDir
    try { & pnpm --dir webf install --frozen-lockfile --ignore-scripts } finally { Pop-Location }
    if ($LASTEXITCODE -ne 0) {
        [Console]::Error.WriteLine("[lkm:error] webf 依赖安装失败 (pnpm install)。")
        Write-Hint "请检查网络与 LKM-desktop/webf 下的 lockfile，修复后重试。"
        exit 1
    }
    # OHOS 定制 fork 的 webf 包不含 Linux 预编译库，从官方同版本包补齐。
    if (-not ($env:OS -eq "Windows_NT")) {
        $uname = & uname -s 2>$null
        if ($uname -eq "Linux") {
            if ($null -eq (Get-Command "python3" -ErrorAction SilentlyContinue)) {
                Write-Hint "未找到 python3，无法补齐 webf Linux 预编译库（Linux 桌面构建可能失败）。"
                exit 1
            }
            Push-Location $RootDir
            try { & python3 (Join-Path $ScriptsDir "prepare_webf_linux.py") } finally { Pop-Location }
            if ($LASTEXITCODE -ne 0) { exit 1 }
        }
    }
}

# assets/webf/ 是生成物、不进 git, 启动前必须重建, 否则客户端缺少小程序资源。
function Build-Webf {
    Write-Log "构建 webf 资源 (pnpm --dir webf build) ..."
    [Console]::WriteLine("")
    Push-Location $DeskDir
    try { & pnpm --dir webf build } finally { Pop-Location }
}

# ---------- 参数解析 ----------
# 不用 param() 块: 旧 dev.bat 是以位置参数转发的(`back`、`--no-run`), 而 param() 会把
# `--no-run` 当成未声明的命名参数直接报错退出。这里统一解析 $args, 同时兼容旧文档里的
# `-Mode back -NoRun` 写法。
$Mode     = "all"
$NoRun    = $false
$ShowHelp = $false
$ModeSeen = $false

$index = 0
while ($index -lt $args.Count) {
    $arg   = [string]$args[$index]
    $lower = $arg.ToLowerInvariant()
    $candidate = $null

    if ($lower -eq "--help" -or $lower -eq "-h" -or $lower -eq "-?" -or $lower -eq "help") {
        $ShowHelp = $true
        break
    }
    elseif ($lower -eq "--no-run" -or $lower -eq "-norun") {
        $NoRun = $true
    }
    elseif ($lower -eq "-mode" -or $lower -eq "--mode") {
        $index++
        if ($index -ge $args.Count) { Exit-UsageError "参数 -Mode 缺少取值。" }
        $candidate = [string]$args[$index]
    }
    elseif ($lower -like "-mode:*" -or $lower -like "--mode:*") {
        $candidate = $arg.Substring($arg.IndexOf(":") + 1)
    }
    else {
        $candidate = $arg
    }

    if ($null -ne $candidate) {
        # 先判「是不是合法模式」: 否则 `back --bogus` 会报成「只能指定一个启动模式」,
        # 真正的问题是 --bogus 写错了。
        $resolved = ConvertTo-Mode $candidate
        if ($null -eq $resolved) { Exit-UsageError ("未知参数: " + $candidate) }
        if ($ModeSeen) { Exit-UsageError "只能指定一个启动模式。" }
        $Mode = $resolved
        $ModeSeen = $true
    }
    $index++
}

if ($ShowHelp) { Show-Usage; exit 0 }

Write-Log ("项目根目录: " + $RootDir)
Write-Log ("模式       : " + $Mode)
[Console]::WriteLine()

# ---------- 前置检查 ----------
# 先查命令和子模块, 再校验端口, 最后才装依赖: 配置写错时不必等 uv 跑完。
if ($Mode -ne "desktop") {
    Require-Command "uv"
    $Python = Get-PythonCommand
    if ($null -eq $Python) {
        [Console]::Error.WriteLine("[lkm:error] 未找到 Python（python 或 python3）。")
        Write-Hint "请安装 Python 3.12+，并确保 python/python3 在 PATH 中。"
        exit 1
    }
    if (-not (Test-Path -LiteralPath (Join-Path $BackDir "pyproject.toml"))) {
        [Console]::Error.WriteLine("[lkm:error] 后端子模块未初始化: $BackDir")
        Write-Hint "请先运行：git submodule update --init --recursive"
        exit 1
    }
    if (-not (Test-Path -LiteralPath (Join-Path $AuthDir "auth/main.py"))) {
        [Console]::Error.WriteLine("[lkm:error] auth 子模块未初始化: $AuthDir")
        Write-Hint "请先运行：git submodule update --init --recursive"
        exit 1
    }
}
if ($Mode -ne "back") {
    Require-Command "flutter"
    Require-Command "node"
    Require-Command "pnpm"
    if (-not (Test-Path -LiteralPath (Join-Path $DeskDir "pubspec.yaml"))) {
        [Console]::Error.WriteLine("[lkm:error] 桌面端子模块未初始化: $DeskDir")
        Write-Hint "请先运行：git submodule update --init --recursive"
        exit 1
    }
}

# --no-run 不监听端口, 与 dev.sh 一致跳过端口校验。
if (-not $NoRun -and $Mode -ne "desktop") {
    $BackPort = Get-Port "BACKEND_PORT" 8000
    # 本地网关: /api/v1/auth/* -> :8001, 其余 -> BackPort (生产由 APISIX 承担)
    $GatewayPort = Get-Port "GATEWAY_PORT" 8002
}

# ---------- 依赖 ----------
# 失败提示与退出均由 Install-Back / Install-Desk 内部处理。
if ($Mode -ne "desktop") { Install-Back }
if ($Mode -ne "back") { Install-Desk }
[Console]::WriteLine()
Write-Log "依赖就绪。"
if ($NoRun) { exit 0 }

# ---------- 数据库 ----------
# 先确认能连上(错连/未启动时报错更直白), 再建 schema。
# 注意: 这两步不要包进函数里取值 —— 原生命令的 stdout 会变成函数返回值,
# 退出码判断就被日志行污染了(实测会让 $LASTEXITCODE 变成字符串数组)。
if ($Mode -ne "desktop") {
    $dbStatus = 0
    Push-Location $BackDir
    try {
        & uv run python (Join-Path $ScriptsDir "check_dev_db.py")
        $dbStatus = $LASTEXITCODE
        if ($dbStatus -eq 0) {
            Write-Log "准备业务库与认证库 schema ..."
            & uv run python (Join-Path $ScriptsDir "prepare_dev_db.py")
            $dbStatus = $LASTEXITCODE
        }
    } finally {
        Pop-Location
    }
    if ($dbStatus -ne 0) { exit $dbStatus }
}

# ---------- 开发密钥与内部缝 ----------
# 密钥补齐逻辑与 dev.sh 共用 scripts/prepare_dev_secrets.py: 已有环境变量或
# LKM-service/.env 配置时不改动, 只为缺失项生成值 (JWT 密钥对写入 deploy/jwt/keys)。
if ($Mode -ne "desktop") {
    Write-Log "准备开发密钥（缺失时自动生成）..."
    $secretJson = $null
    Push-Location $BackDir
    try {
        $secretJson = (& uv run python (Join-Path $ScriptsDir "prepare_dev_secrets.py") --json) -join "`n"
        $secretStatus = $LASTEXITCODE
    } finally {
        Pop-Location
    }
    if ($secretStatus -ne 0) {
        [Console]::Error.WriteLine("[lkm:error] 生成开发密钥失败。")
        exit 1
    }
    if (-not [string]::IsNullOrWhiteSpace($secretJson)) {
        $secrets = $secretJson | ConvertFrom-Json
        foreach ($name in $secrets.PSObject.Properties.Name) {
            [Environment]::SetEnvironmentVariable($name, [string]$secrets.$name)
        }
    }

    # 双形态退役后 auth 是后端的硬依赖: 注入内部缝地址/令牌 (与 dev.sh 默认值一致)。
    if ([string]::IsNullOrWhiteSpace($env:LKM_SERVICE_HTTP_URL)) {
        $env:LKM_SERVICE_HTTP_URL = "http://127.0.0.1:$BackPort"
    }
    if ([string]::IsNullOrWhiteSpace($env:LKM_AUTH_HTTP_URL)) {
        $env:LKM_AUTH_HTTP_URL = "http://127.0.0.1:8001"
    }
    if ([string]::IsNullOrWhiteSpace($env:LKM_AUTH_HTTP_TOKEN)) {
        $env:LKM_AUTH_HTTP_TOKEN = "dev-internal-auth-token-change-me-32chars"
    }
    # 桌面端 Web 调试（flutter run -d web-server）的跨域来源；空列表会拒掉浏览器请求。
    if ([string]::IsNullOrWhiteSpace($env:LKM_CORS_ORIGINS)) {
        $env:LKM_CORS_ORIGINS = "http://localhost:8080,http://127.0.0.1:8080,http://localhost:8081,http://127.0.0.1:8081"
    }
}

# ---------- webf 资源 ----------
if ($Mode -ne "back") {
    Build-Webf
    if ($LASTEXITCODE -ne 0) {
        [Console]::Error.WriteLine("[lkm:error] webf 资源构建失败。")
        Write-Hint "请检查 LKM-desktop/webf 的构建日志（pnpm --dir webf build）。"
        exit 1
    }
}

# ---------- 启动进程 ----------
# 任一进程退出即整体退出并沿用其退出码, 与 dev.sh 一致。
# Windows 用 taskkill /T 杀进程树; Unix 递归 pgrep。uv 若先于 python 退出,
# 孙进程回收是尽力而为 (Ctrl+C 时同一控制台进程组已收到信号)。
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

$Procs = @()
$ExitCode = 0
try {
    if ($Mode -ne "desktop") {
        $Uv = (Get-Command "uv").Source
        if ([string]::IsNullOrWhiteSpace($Uv)) { $Uv = "uv" }
        Write-Log "启动 AUTH 进程: python -m auth.main (8001)"
        $Procs += Start-Process -FilePath $Uv -ArgumentList @("run", "python", "-m", "auth.main") `
            -WorkingDirectory $BackDir -PassThru -NoNewWindow
        Write-Log "启动后端: uvicorn main:app --reload --port $BackPort"
        [Console]::WriteLine()
        $Procs += Start-Process -FilePath $Uv `
            -ArgumentList @("run", "uvicorn", "main:app", "--reload", "--port", "$BackPort") `
            -WorkingDirectory $BackDir -PassThru -NoNewWindow
        Write-Log "启动本地网关: /api/v1/auth -> :8001，其余 -> :$BackPort（:$GatewayPort）"
        $Procs += Start-Process -FilePath $Python `
            -ArgumentList @((Join-Path $ScriptsDir "dev_gateway.py"), "--listen", "$GatewayPort", "--backend-port", "$BackPort", "--auth-port", "8001") `
            -WorkingDirectory $RootDir -PassThru -NoNewWindow
    }
    if ($Mode -ne "back") {
        $device = Get-DesktopDevice
        Write-Log ("启动桌面端: flutter run -d " + $device)
        [Console]::WriteLine()
        $flutterArgs = @("run", "-d", $device)
        # 分发更新配置来自根 .env（或同名环境变量）；未配置则客户端默认关闭更新检查。
        $distApiBaseUrl = $env:DISTRIBUTION_API_BASE_URL
        if ([string]::IsNullOrEmpty($distApiBaseUrl)) { $distApiBaseUrl = Get-EnvFileValue "DISTRIBUTION_API_BASE_URL" }
        $distProductId = $env:DISTRIBUTION_PRODUCT_ID
        if ([string]::IsNullOrEmpty($distProductId)) { $distProductId = Get-EnvFileValue "DISTRIBUTION_PRODUCT_ID" }
        if (-not [string]::IsNullOrEmpty($distApiBaseUrl)) {
            $flutterArgs += "--dart-define=DISTRIBUTION_API_BASE_URL=$distApiBaseUrl"
        }
        if (-not [string]::IsNullOrEmpty($distProductId)) {
            $flutterArgs += "--dart-define=DISTRIBUTION_PRODUCT_ID=$distProductId"
        }
        # 后端同起时客户端指向本地网关, 否则 /api/v1/auth/* 会 404。
        if ($Mode -ne "desktop") {
            $flutterArgs += "--dart-define=LKM_SERVER_URL=http://127.0.0.1:$GatewayPort"
        }
        if ($env:OS -eq "Windows_NT") {
            # flutter 是 .bat: Start-Process 不能直接执行, 经 cmd.exe 转发。
            $Procs += Start-Process -FilePath "cmd.exe" `
                -ArgumentList (@("/c", "flutter") + $flutterArgs) `
                -WorkingDirectory $DeskDir -PassThru -NoNewWindow
        }
        else {
            $Procs += Start-Process -FilePath "flutter" `
                -ArgumentList $flutterArgs `
                -WorkingDirectory $DeskDir -PassThru -NoNewWindow
        }
    }

    while ($true) {
        $done = @($Procs | Where-Object { $_.HasExited })
        if ($done.Count -gt 0) { $ExitCode = $done[0].ExitCode; break }
        Start-Sleep -Milliseconds 500
    }
}
finally {
    $running = @($Procs | Where-Object { -not $_.HasExited })
    if ($running.Count -gt 0) { Write-Log "收到退出信号，正在停止..." }
    foreach ($proc in $Procs) {
        if (-not $proc.HasExited) { Stop-ProcessTree -ProcessId $proc.Id }
        $proc.WaitForExit(5000) | Out-Null
    }
}
exit $ExitCode
