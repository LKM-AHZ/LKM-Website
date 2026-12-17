#!/usr/bin/env bash
#
# LKM 统一开发服务器启动脚本
#
# 用法：
#   ./dev.sh            # 启动 AUTH(:8001)、业务后端(:8000) 与桌面端(flutter run)
#   ./dev.sh all        # 同上
#   ./dev.sh back       # 只启动 AUTH 与业务后端
#   ./dev.sh desktop    # 只启动桌面端（桌面/桌面端）
#   ./dev.sh --no-run   # 只安装依赖，不启动服务
#   ./dev.sh back --no-run  # 只安装后端依赖
#   ./dev.sh desktop --no-run  # 只安装桌面端依赖
#
set -euo pipefail

# 脚本所在目录（根目录）与各子项目路径
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKEND_DIR="$ROOT_DIR/LKM-service"
AUTH_DIR="$ROOT_DIR/LKM-auth"
DESKTOP_DIR="$ROOT_DIR/LKM-desktop"

# core/auth 已拆到独立仓 LKM-auth：按 sibling 布局把源码树注入 import 路径。
export PYTHONPATH="$AUTH_DIR${PYTHONPATH:+:$PYTHONPATH}"

# 默认端口（都可覆盖：与既有服务撞端口时按需换）
BACKEND_PORT="${BACKEND_PORT:-8000}"
# 本地网关：/api/v1/auth/* -> :8001，其余 -> BACKEND_PORT（生产由 APISIX 承担）
GATEWAY_PORT="${GATEWAY_PORT:-8002}"

# 双形态退役后认证只由独立 AUTH 进程提供：本地开发同时起 auth（固定 8001，见 auth/main.py）
# 并通过内部缝地址/令牌把 backend 指过去。
export LKM_SERVICE_HTTP_URL="${LKM_SERVICE_HTTP_URL:-http://127.0.0.1:$BACKEND_PORT}"
export LKM_AUTH_HTTP_URL="${LKM_AUTH_HTTP_URL:-http://127.0.0.1:8001}"
export LKM_AUTH_HTTP_TOKEN="${LKM_AUTH_HTTP_TOKEN:-dev-internal-auth-token-change-me-32chars}"

# 桌面端 Web 调试（flutter run -d web-server）的跨域来源；空列表会拒掉浏览器请求。
export LKM_CORS_ORIGINS="${LKM_CORS_ORIGINS:-http://localhost:8080,http://127.0.0.1:8080,http://localhost:8081,http://127.0.0.1:8081}"

# 读取根 .env 的键值（不 source，避免执行文件内容）；shell 环境变量优先。
env_file_value() {
  local key="$1" value
  [ -f "$ROOT_DIR/.env" ] || return 0
  value="$(sed -n "s/^${key}=//p" "$ROOT_DIR/.env" | tail -n 1 | tr -d '\r')"
  value="${value%\"}"; value="${value#\"}"
  value="${value%\'}"; value="${value#\'}"
  printf '%s' "$value"
}

log() {
  echo -e "\033[1;36m[lkm]\033[0m $*"
}

error() {
  echo -e "\033[1;31m[lkm:error]\033[0m $*" >&2
}

hint() {
  echo -e "\033[1;33m[lkm:hint]\033[0m $*" >&2
}

# 检查命令是否存在；缺失时给出该环境下的安装/加载方式。
require_cmd() {
  local cmd="$1"
  command -v "$cmd" >/dev/null 2>&1 && return 0
  error "未找到命令 '$cmd'。"
  case "$cmd" in
    node)
      hint "Node.js 由 nvm 管理时，在 ~/.zshrc 或 ~/.bashrc 中加载：source \"\$HOME/.nvm/nvm.sh\""
      hint "或安装 Node.js 18+ 后确保其 bin 目录在 PATH 中。"
      ;;
    pnpm)
      hint "安装 pnpm：npm install -g pnpm（或 corepack enable）。"
      ;;
    flutter)
      hint "需要 Flutter OHOS 定制版，并确保 flutter 在 PATH 中。"
      ;;
    uv)
      hint "安装 uv：curl -LsSf https://astral.sh/uv/install.sh | sh"
      ;;
    python3)
      hint "请安装 Python 3.12+（需提供 python3 命令）。"
      ;;
    *)
      hint "请安装 '$cmd' 后重试。"
      ;;
  esac
  exit 1
}

validate_port() {
  local name="$1" value="$2"
  if [[ ! "$value" =~ ^[0-9]{1,5}$ ]] || (( 10#$value < 1 || 10#$value > 65535 )); then
    error "$name 必须是 1–65535 之间的端口号（当前: $value）。"
    exit 2
  fi
}

install_deps() {
  if [ ! -f "$BACKEND_DIR/pyproject.toml" ]; then
    error "未找到 $BACKEND_DIR/pyproject.toml（子模块未初始化？）。"
    hint "请先运行：git submodule update --init --recursive"
    return 1
  fi
  log "安装后端依赖 (uv sync)..."
  if ! (cd "$BACKEND_DIR" && uv sync); then
    error "后端依赖安装失败 (uv sync)。"
    hint "请检查网络与 LKM-service/pyproject.toml，修复后重试。"
    return 1
  fi
}

run_backend() {
  if [ ! -d "$BACKEND_DIR" ]; then
    error "目录不存在: $BACKEND_DIR（子模块未初始化？）"
    return 1
  fi
  log "启动后端: uvicorn main:app --reload --port $BACKEND_PORT"
  (cd "$BACKEND_DIR" && uv run uvicorn main:app --reload --port "$BACKEND_PORT")
}

run_auth() {
  log "启动 AUTH 进程: python -m auth.main (8001)"
  (cd "$BACKEND_DIR" && uv run python -m auth.main)
}

# 客户端只配一个 LKM 地址，而 /api/v1/auth/* 在独立 AUTH 进程里；本地没有
# APISIX，用这个薄网关把前缀分流，客户端指向 :$GATEWAY_PORT 即可登录。
run_gateway() {
  log "启动本地网关: /api/v1/auth -> :8001，其余 -> :$BACKEND_PORT（:$GATEWAY_PORT）"
  python3 "$ROOT_DIR/scripts/dev_gateway.py" \
    --listen "$GATEWAY_PORT" --backend-port "$BACKEND_PORT" --auth-port 8001
}

# 桌面端设备：按当前平台选，可用 DESKTOP_DEVICE 覆盖。
desktop_device() {
  if [ -n "${DESKTOP_DEVICE:-}" ]; then
    echo "$DESKTOP_DEVICE"
    return
  fi
  case "$(uname -s)" in
    Darwin*) echo macos ;;
    MINGW*|MSYS*|CYGWIN*) echo windows ;;
    *) echo linux ;;
  esac
}

# OH-Flutter 3.50 的 Linux x64 定制 Dart SDK 要求 sqrtf@GLIBC_2.43；旧宿主
# （如 Ubuntu 24.04 / glibc 2.39）需要在首次下载后放宽该版本需求，否则工具链
# 无法启动。首次 flutter 调用会先下载 SDK（随后工具构建失败），所以用 || true。
prepare_ohos_dart() {
  [ "$(uname -s)" = "Linux" ] || return 0
  if ! command -v python3 >/dev/null 2>&1; then
    hint "未找到 python3，无法应用 Dart SDK glibc 兼容补丁（Linux 桌面构建可能失败）。"
    return 0
  fi
  local root
  root="$(dirname "$(dirname "$(readlink -f "$(command -v flutter)")")")"
  if [ ! -x "$root/bin/cache/dart-sdk/bin/dart" ]; then
    log "首次启动 Flutter，下载定制 Dart SDK..."
    flutter --version >/dev/null 2>&1 || true
  fi
  if ! python3 "$DESKTOP_DIR/buildtools/ohos/patch-ohos-dart-glibc.py" "$root"; then
    error "Dart SDK glibc 兼容补丁失败。"
    return 1
  fi
  if ! python3 "$DESKTOP_DIR/buildtools/ohos/patch-ohos-dart-sdk-hash.py" "$root"; then
    error "Dart SDK hash 兼容补丁失败。"
    return 1
  fi
}

install_desktop_deps() {
  if [ ! -f "$DESKTOP_DIR/pubspec.yaml" ]; then
    error "未找到 $DESKTOP_DIR/pubspec.yaml（子模块未初始化？）。"
    hint "请先运行：git submodule update --init --recursive"
    return 1
  fi
  prepare_ohos_dart
  log "安装桌面端依赖 (flutter pub get)..."
  if ! (cd "$DESKTOP_DIR" && flutter pub get); then
    error "桌面端依赖安装失败 (flutter pub get)。"
    hint "若上方出现 'No Hmos SDK found'，说明 Flutter OHOS 定制版找不到鸿蒙 SDK。"
    hint "加载项目工具链后重试：source \"$DESKTOP_DIR/buildtools/env-ohos.sh\""
    hint "或导出 DEVECO_SDK_HOME 指向 HarmonyOS SDK 根目录（含 default/sdk-pkg.json）。"
    return 1
  fi
  log "安装 webf 依赖 (pnpm install)..."
  if ! (cd "$DESKTOP_DIR" && pnpm --dir webf install --frozen-lockfile --ignore-scripts); then
    error "webf 依赖安装失败 (pnpm install)。"
    hint "请检查网络与 LKM-desktop/webf 下的 lockfile，修复后重试。"
    return 1
  fi
  # OHOS 定制 fork 的 webf 包不含 Linux 预编译库，从官方同版本包补齐。
  if [ "$(uname -s)" = "Linux" ]; then
    if command -v python3 >/dev/null 2>&1; then
      python3 "$ROOT_DIR/scripts/prepare_webf_linux.py" || return 1
    else
      hint "未找到 python3，无法补齐 webf Linux 预编译库（Linux 桌面构建可能失败）。"
    fi
  fi
}

# assets/webf/ 是生成物、不进 git，启动前必须重建，否则客户端缺少小程序资源。
build_webf() {
  log "构建 webf 资源 (pnpm --dir webf build)..."
  (cd "$DESKTOP_DIR" && pnpm --dir webf build)
}

run_desktop() {
  if [ ! -d "$DESKTOP_DIR" ]; then
    error "目录不存在: $DESKTOP_DIR（子模块未初始化？）"
    return 1
  fi
  local device
  device="$(desktop_device)"
  log "启动桌面端: flutter run -d $device"
  # stdin 接 /dev/null：后台进程组读终端会被 SIGTTIN 挂起且无法交互；
  # 需要热重载等交互键时请单独在 LKM-desktop 下运行 flutter run。
  # 后端同起时客户端指向本地网关，否则 /api/v1/auth/* 会 404。
  # 分发更新配置来自根 .env（或同名环境变量）；未配置则客户端默认关闭更新检查。
  local dist_defines=()
  local dist_api_base_url="${DISTRIBUTION_API_BASE_URL:-$(env_file_value DISTRIBUTION_API_BASE_URL)}"
  local dist_product_id="${DISTRIBUTION_PRODUCT_ID:-$(env_file_value DISTRIBUTION_PRODUCT_ID)}"
  if [ -n "$dist_api_base_url" ]; then
    dist_defines+=("--dart-define=DISTRIBUTION_API_BASE_URL=$dist_api_base_url")
  fi
  if [ -n "$dist_product_id" ]; then
    dist_defines+=("--dart-define=DISTRIBUTION_PRODUCT_ID=$dist_product_id")
  fi
  if [ "$MODE" != "desktop" ]; then
    (cd "$DESKTOP_DIR" && flutter run -d "$device" \
      --dart-define=LKM_SERVER_URL="http://127.0.0.1:$GATEWAY_PORT" \
      "${dist_defines[@]}" </dev/null)
  else
    (cd "$DESKTOP_DIR" && flutter run -d "$device" \
      "${dist_defines[@]}" </dev/null)
  fi
}

# 缺失的开发密钥自动补齐；已有环境变量/.env 配置时不改动。
prepare_dev_secrets() {
  local output
  log "准备开发密钥（缺失时自动生成）..."
  if ! output="$(cd "$BACKEND_DIR" && uv run python "$ROOT_DIR/scripts/prepare_dev_secrets.py" --shell)"; then
    error "生成开发密钥失败。"
    exit 1
  fi
  [ -z "$output" ] || eval "$output"
}

# 未知参数不能悄悄启动服务。双形态退役后 auth 是后端的硬依赖；
# 无参默认 all = 后端（AUTH + backend）+ 桌面端。
MODE="all"
MODE_SEEN=false
NO_RUN=false
for arg in "$@"; do
  case "$arg" in
    all|back|desktop|后端|桌面|桌面端)
      if [ "$MODE_SEEN" = true ]; then
        error "只能指定一个启动模式。"
        exit 2
      fi
      MODE_SEEN=true
      case "$arg" in
        back|后端) MODE="back" ;;
        desktop|桌面|桌面端) MODE="desktop" ;;
        *) MODE="all" ;;
      esac
      ;;
    --no-run) NO_RUN=true ;;
    *) error "未知参数: $arg（用法: ./dev.sh [all|back|desktop] [--no-run]）"; exit 2 ;;
  esac
done

# OH-Flutter 3.50 在找不到 HarmonyOS SDK 时会让 flutter pub get 退出非零，
# 即使依赖已经解析成功；桌面模式统一加载项目环境脚本（Windows 走 dev.ps1）。
if [ "$MODE" != "back" ] && [ "$(uname -s)" = "Linux" ] \
  && [ -f "$DESKTOP_DIR/buildtools/env-ohos.sh" ]; then
  # shellcheck disable=SC1091
  source "$DESKTOP_DIR/buildtools/env-ohos.sh"
fi

if [ "$MODE" != "desktop" ]; then
  require_cmd uv
  require_cmd python3
  if [ ! -f "$AUTH_DIR/auth/main.py" ]; then
    error "未找到 $AUTH_DIR/auth/main.py（auth 子模块未初始化？）。"
    hint "请先运行：git submodule update --init --recursive"
    exit 1
  fi
  if [ "$NO_RUN" = false ]; then
    validate_port BACKEND_PORT "$BACKEND_PORT"
    validate_port GATEWAY_PORT "$GATEWAY_PORT"
  fi
fi
if [ "$MODE" != "back" ]; then
  require_cmd flutter
  require_cmd node
  require_cmd pnpm
fi

if [ "$MODE" != "desktop" ]; then install_deps; fi
if [ "$MODE" != "back" ]; then install_desktop_deps; fi
if [ "$NO_RUN" = true ]; then
  log "依赖安装完成。"
  exit 0
fi

if [ "$MODE" != "desktop" ]; then
  (cd "$BACKEND_DIR" && uv run python "$ROOT_DIR/scripts/check_dev_db.py")
  log "准备业务库与认证库 schema..."
  (cd "$BACKEND_DIR" && uv run python "$ROOT_DIR/scripts/prepare_dev_db.py")
  prepare_dev_secrets
fi

# 每个服务独占进程组，退出时连 uv/python 等孙进程一起停止，
# 避免 Ctrl+C 后留下监听端口的子进程。
set -m
pids=()
cleanup() {
  trap - HUP INT TERM EXIT
  if (( ${#pids[@]} == 0 )); then return; fi
  log "收到退出信号，正在停止..."
  for p in "${pids[@]}"; do
    kill -TERM -- "-$p" 2>/dev/null || kill -TERM "$p" 2>/dev/null || true
  done
  for p in "${pids[@]}"; do
    wait "$p" 2>/dev/null || true
  done
  # uv 可能先退出，实际监听端口的孙进程仍在收尾；等进程组清空再退出。
  for _ in {1..50}; do
    local active=false
    for p in "${pids[@]}"; do
      if kill -0 -- "-$p" 2>/dev/null; then active=true; fi
    done
    if [ "$active" = false ]; then return; fi
    sleep 0.1
  done
  for p in "${pids[@]}"; do
    kill -KILL -- "-$p" 2>/dev/null || true
  done
}
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP
trap cleanup EXIT

if [ "$MODE" != "desktop" ]; then
  run_auth & pids+=("$!")
  run_backend & pids+=("$!")
  run_gateway & pids+=("$!")
fi
if [ "$MODE" != "back" ]; then
  build_webf
  run_desktop & pids+=("$!")
fi

# 无参 wait 永远返回 0；轮询首个退出者并保留其退出码。
# macOS 自带 Bash 3.2 不支持 wait -n。
status=0
while :; do
  for p in "${pids[@]}"; do
    if ! kill -0 "$p" 2>/dev/null; then
      wait "$p" || status=$?
      break 2
    fi
  done
  sleep 1
done
exit "$status"
