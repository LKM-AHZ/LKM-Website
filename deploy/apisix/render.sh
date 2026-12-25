#!/bin/sh
# APISIX standalone 配置渲染器（M5 7.2.4）：
# 本脚本是网关配置的**唯一模板展开点**，把 deploy/apisix/apisix.yaml 里的占位替换成实值后
# 写入共享卷，供 APISIX 的 yaml config_provider 自动加载。占位共五类：
#   __SSL_SECTION__        certbot 证书 → 内联 PEM 的 ssls 段（standalone 只收内联 PEM）
#   __COMMUNITY_HOSTS__    社区域名 + www（各 API/认证路由 / ACME / http→https 的 hosts）
#   __COMMUNITY_ORIGINS__  CORS allow_origins（https:// + www）
#   __MAX_BODY_SIZE__      请求体上限（与后端 max_upload_bytes 同源，见 README/路线图）
#   __BOT_MAX_BODY_SIZE__  bot 面板请求体上限（**独立来源** LKM_BOT_MAX_UPLOAD_BYTES：
#                          bot 允许单文件 512MB，远大于社群站的 100MB，不可复用上面那个）
#   __BOT_BASE_PATH__      bot API 子路径前缀（来源 LKM_BOT_BASE_PATH，默认 /bot）：
#                          路由 uri 与剥前缀正则的匹配串，必须与面板运行期的 dashboard base
#                          同值，否则路由空转（改了这里要同时改 compose 的 lkmbot 服务 /
#                          k8s 的 lkm-gateway-config）
#   __UPSTREAM_SUFFIX__    upstream 服务名后缀（compose 空 / k8s `.lkm.svc.cluster.local`）
#   __DNS_RESOLVER__       上游 DNS（compose 127.0.0.11 / k8s CoreDNS ClusterIP）
#   __REDIS_MASTER__       limit-count 共享计数 Redis 主端点（默认 `redis`：
#                          compose 服务名 / k8s 由 redis-master-controller 维护的 Service）
#
# 本脚本同时渲染**两个**产物：apisix.yaml（路由）与 config.yaml（APISIX 自身配置）。
# config.yaml 里只有 DNS 解析这一处随运行时变化，故也纳入同一模板展开点，
# 避免 k8s 侧另存一份 config.yaml 副本（第二真相源）。
# 域名只需在 APISIX_COMMUNITY_DOMAINS 一处改，hosts 与 CORS 来源一并跟随——此前这两者在
# 模板里各硬编码 12+8 处，改域名必漏。（官网域已迁出为独立部署，不再由本网关承载。）
# - 缺证书时生成自签占位（CN=域名，1 天有效），保证 APISIX 冷启动即有证书可起。
# - 每 30s 观察证书/公钥/模板变化，变化后重渲染；另保留 6h 周期刷新。
# - 先生成并校验临时产物，再同 inode 发布，兼容单文件挂载。
set -e

# 社区域名（承载 /api、/graphql、前台与后台认证面；官网域已迁至独立服务器，不在此处）
COMMUNITY="${APISIX_COMMUNITY_DOMAINS:-localhost}"
# 多域名的分隔符规整：下游（hosts_of / origins_of / ssl_block 的 `for d in …`，以及取首个裸域的
# `${COMMUNITY%% *}`）**一律按空格切词**，而 .env 里紧邻的 LKM_ALLOWED_HOSTS 是逗号分隔 ——
# 照那边写法填 `a.com,b.com` 会被当成**一个**域名：hosts 渲染成 `a.com,b.com`，路由静默匹配
# 不上且不报错。故此处把逗号与任意空白收敛成单空格、并去掉首尾空白：两种写法都接受，且渲染侧
# 与 tools/preflight.py 的证书检查共用这条规则，不再各切各的。
COMMUNITY="$(printf '%s' "$COMMUNITY" | tr -s ',[:space:]' ' ' | sed -e 's/^ *//' -e 's/ *$//')"
SRC="${APISIX_SRC:-/src/apisix.yaml}"
OUT="${APISIX_OUT:-/out/apisix.yaml}"
SRC_CONFIG="${APISIX_SRC_CONFIG:-/src/config.yaml}"
OUT_CONFIG="${APISIX_OUT_CONFIG:-/out/config.yaml}"
CERT_ROOT="${APISIX_CERT_ROOT:-/etc/letsencrypt/live}"
# upstream 服务名后缀：compose 留空（Docker 内嵌 DNS 解析短名）；
# k8s 置 `.lkm.svc.cluster.local`（CoreDNS 不补 search domain，裸短名查不到）
UPSTREAM_SUFFIX="${APISIX_UPSTREAM_SUFFIX:-}"
# 上游 DNS 解析器：compose 为 Docker 内嵌 DNS；k8s 为 CoreDNS ClusterIP
DNS_RESOLVER="${APISIX_DNS_RESOLVER:-127.0.0.11}"
# 请求体上限：与后端 LKM_MAX_UPLOAD_BYTES 取同一来源（compose 下发同一个 env），
# 使「网关拒收」与「应用校验」用同一个数，不再两处手改。
MAX_BODY_SIZE="${APISIX_MAX_BODY_SIZE:-104857600}"
# bot 面板请求体上限：与 bot 路由**独立**（compose 由 .env 的 LKM_BOT_MAX_UPLOAD_BYTES 下发，
# k8s 直接放 lkm-gateway-config——它只有网关消费，无应用侧同源对象），
# 默认 550000000 ≈ 550MB（bot 应用侧单文件上限 512MB + multipart 开销）。刻意不复用
# MAX_BODY_SIZE：那个数被社群站后端与网关共用，改它会把社群站的上限一起抬高。
BOT_MAX_BODY_SIZE="${APISIX_BOT_MAX_BODY_SIZE:-550000000}"
# bot 面板子路径前缀：路由 uri 与 proxy-rewrite 剥前缀正则都由它展开（占位 __BOT_BASE_PATH__）。
# compose 侧来源 .env 的 LKM_BOT_BASE_PATH（k8s 侧放 lkm-gateway-config），与面板自身的
# BOT_DASHBOARD_BASE_PATH 同一变量——两面必须同值，否则路由匹配不到面板 API。**不带尾斜杠**（正则里紧跟 `/(.*)`，带斜杠会多出一级）。
BOT_BASE_PATH="${APISIX_BOT_BASE_PATH:-/bot}"
# RS256 网关验签（批 5）：公钥 PEM 文件路径（未配置/文件不存在 → 网关不做 JWT 校验）。
# 公钥非机密，但由部署期生成，故以文件挂载而非写进模板；consumer/claim/cookie 三项
# 必须与 LKM-service 侧 jwt_keys.GATEWAY_KEY 及 admin 会话 cookie 名一致（有静态测试锁）。
JWT_PUBLIC_KEY_FILE="${APISIX_JWT_PUBLIC_KEY_FILE:-}"
JWT_CONSUMER="${APISIX_JWT_CONSUMER:-lkm_rs256}"
JWT_KEY_CLAIM="${APISIX_JWT_KEY_CLAIM:-lkm}"
JWT_COOKIE="${APISIX_JWT_COOKIE:-admin_session}"
# 共享限流 Redis 主端点（APISIX limit-count 不认 Sentinel，指向稳定 Service/主节点）
REDIS_MASTER="${APISIX_REDIS_MASTER:-redis}"
# APISIX_RENDER_ONCE=1 → 只渲染一次后退出（测试用；生产默认常驻循环）
RENDER_ONCE="${APISIX_RENDER_ONCE:-0}"
# 严格 TLS：置 1 时缺证书不再自签兜底，直接失败。生产应置 1——
# 自签占位能骗过 APISIX 启动，但浏览器会报证书不受信，等于把配置错误留到用户侧。
REQUIRE_TLS="${APISIX_REQUIRE_TLS:-0}"
case "$REQUIRE_TLS" in
    0|1) ;;
    *) echo '[apisix-render] APISIX_REQUIRE_TLS must be 0 or 1' >&2; exit 1 ;;
esac
CERT_CHECK_INTERVAL="${APISIX_CERT_CHECK_INTERVAL:-30}"
case "$CERT_CHECK_INTERVAL" in
    ''|*[!0-9]*|0) echo '[apisix-render] APISIX_CERT_CHECK_INTERVAL must be positive' >&2; exit 1 ;;
esac

# 域名合法性：空 / 本地回环 / 示例域在严格模式下直接拒绝。
# 占位域名不会让渲染失败，只会让路由与证书 SNI 指向一个永不解析的 host。
if [ "$REQUIRE_TLS" = "1" ]; then
    if [ -z "$COMMUNITY" ]; then
        echo "[apisix-render] ERROR APISIX_REQUIRE_TLS=1 但 APISIX_COMMUNITY_DOMAINS 为空" >&2
        exit 1
    fi
    for d in $COMMUNITY; do
        case "$d" in
            *localhost*|*127.0.0.1*|*example*|*change-me*|*your-*)
                echo "[apisix-render] ERROR 域名仍是占位：$d（APISIX_REQUIRE_TLS=1 要求真实域名）" >&2
                exit 1
                ;;
        esac
    done
fi

# 两个请求体上限会原样落进 YAML 标量，非数字会让整条路由校验失败（APISIX 静默拒载），
# 故在渲染前先拦住；子路径前缀缺 `/` 会让 proxy-rewrite 正则匹配不到，路由空转而只表现为 404
case "$MAX_BODY_SIZE" in
    ''|*[!0-9]*)
        echo "[apisix-render] APISIX_MAX_BODY_SIZE 必须是非负整数，当前：$MAX_BODY_SIZE" >&2
        exit 1
        ;;
esac
case "$BOT_MAX_BODY_SIZE" in
    ''|*[!0-9]*)
        echo "[apisix-render] APISIX_BOT_MAX_BODY_SIZE 必须是非负整数，当前：$BOT_MAX_BODY_SIZE" >&2
        exit 1
        ;;
esac
case "$BOT_BASE_PATH" in
    /*) ;;
    *)
        echo "[apisix-render] APISIX_BOT_BASE_PATH 必须以 / 开头，当前：$BOT_BASE_PATH" >&2
        exit 1
        ;;
esac

# 环境变量会内插进 sed 的 `s|..|..|` 替换串：`&`（展开为整个匹配）、`\`、`|` 都有特殊含义，
# 不转义时产物被静默改写（残留占位检查救不了——占位确实被替换掉了，只是值坏了）
esc() { printf '%s' "$1" | sed 's/[&|\\]/\\&/g'; }

# 把 PEM 文件按缩进写入 YAML 块标量。必须补尾换行：源文件缺尾换行时 sed 不会补，
# 下一行（如 `    key: |`、`  - snis:`）会拼到 `-----END ...-----` 之后，整份 YAML 解析失败
indent_pem() { printf '%s\n' "$(cat "$1")" | sed "s/^/$2/"; }

# 证书按域名逐个签发目录（不带引号：后续用于 for 循环词分割）
# 注：bot 面板已并入社群域的子路径 /bot/（不再有独立子域）；官网域已迁至独立服务器，
# 故证书/SNI/ACME 只覆盖社群这一个域。
DOMAINS="$COMMUNITY"

# 下列变量注入 YAML 数组/标量，只用逗号+空格分隔，不含 sed 分隔符 `|` 与换行
hosts_of() {  # hosts_of "<空格分隔域名>" → "d1, www.d1, d2, www.d2"
    out=""
    for d in $1; do
        out="$out$d, www.$d, "
    done
    printf '%s' "$out" | sed 's/, $//'
}
COMMUNITY_HOSTS="$(hosts_of "$COMMUNITY")"
# MinIO 路由的 Host 改写目标：取社群主域名（裸域，不带 www）——须与后端
# LKM_S3_PUBLIC_ENDPOINT_URL 的 host 一致，否则 S3 预签名校验失败
COMMUNITY_DOMAIN="${COMMUNITY%% *}"
origins_of() {  # origins_of "<空格分隔域名>" → "https://d1,https://www.d1,..."
    out=""
    for d in $1; do
        # 必须写成 ${out}：$outhttps 会被 shell 贪婪解析成变量名 "outhttps"（空值），吃掉 scheme
        out="${out}https://$d,https://www.$d,"
    done
    printf '%s' "$out" | sed 's/,$//'
}
COMMUNITY_ORIGINS="$(origins_of "$COMMUNITY")"

ensure_selfsigned() {
    domain="$1"
    dir="$CERT_ROOT/$domain"
    cert="$dir/fullchain.pem"
    key="$dir/privkey.pem"
    if [ ! -f "$cert" ] || [ ! -f "$key" ]; then
        # 严格模式（APISIX_REQUIRE_TLS=1，生产）：缺证书直接失败，不生成自签占位。
        # 自签占位能骗过 APISIX 启动，但浏览器会报证书不受信——把「证书没配好」这件事
        # 从用户侧搬到部署侧，才是这个开关的意义。
        if [ "$REQUIRE_TLS" = "1" ]; then
            echo "[apisix-render] ERROR APISIX_REQUIRE_TLS=1 但缺少 $domain 的证书：" >&2
            echo "[apisix-render]       期望 $cert 与 $key" >&2
            echo "[apisix-render]       请先签发（见 docs/deployment/DEPLOYMENT.md「首次签发 HTTPS 证书」）" >&2
            return 1
        fi
        # alpine 基础镜像不含 openssl CLI，按需安装（失败不致命：已有证书时根本不走这里）
        apk add --no-cache openssl >/dev/null 2>&1 || true
        # **只告警不中断**：本函数在顶层被调用（set -e 生效），mkdir/openssl 失败若直接抛出，
        # 整个渲染脚本会连 render_once 都走不到——而缺证书只是该域本轮拿不到自签占位
        if ! { mkdir -p "$dir" && openssl req -x509 -nodes -newkey rsa:2048 -days 1 \
            -keyout "$key" -out "$cert" -subj "/CN=$domain" >/dev/null 2>&1; }; then
            echo "[apisix-render] WARN 自签证书生成失败（$domain），本轮继续用已有/无证书" >&2
        fi
    fi
}

ssl_block() {
    tmp="$1"
    count=0
    {
        echo "ssls:"
        for d in $DOMAINS; do
            cert="$CERT_ROOT/$d/fullchain.pem"
            key="$CERT_ROOT/$d/privkey.pem"
            if [ ! -f "$cert" ] || [ ! -f "$key" ]; then
                continue
            fi
            count=$((count + 1))
            # SNI 列表必须与路由 hosts 一致（各域均带 www 变体；bot 面板已并入社群域子路径，
            # 不再有独立 SNI 条目）
            echo "  - snis:"
            echo "    - $d"
            echo "    - www.$d"
            echo "    cert: |"
            indent_pem "$cert" "      "
            echo "    key: |"
            indent_pem "$key" "      "
        done
    } > "$tmp"
    # 无任何可用证书 → 显式空列表（避免 ssls: null）
    if [ "$count" -eq 0 ]; then
        echo "ssls: []" > "$tmp"
    fi
    return 0
}

jwt_sections() {
    # $1=consumers 段输出文件，$2=路由内 plugins 段输出文件。
    # 未配置公钥文件 → 两个文件都留空（网关不做 JWT 校验，应用层照常验签）。
    c_out="$1"
    r_out="$2"
    : > "$c_out"
    : > "$r_out"
    if [ -z "$JWT_PUBLIC_KEY_FILE" ] || [ ! -f "$JWT_PUBLIC_KEY_FILE" ]; then
        echo "[apisix-render] 未配置 APISIX_JWT_PUBLIC_KEY_FILE（或文件不存在）：网关不做 JWT 验签" >&2
        return 0
    fi
    {
        echo "consumers:"
        echo "  - username: $JWT_CONSUMER"
        echo "    plugins:"
        echo "      jwt-auth:"
        echo "        key: $JWT_KEY_CLAIM"
        echo "        algorithm: RS256"
        echo "        public_key: |"
        indent_pem "$JWT_PUBLIC_KEY_FILE" "          "
        # APISIX 3.9 的 jwt-auth consumer schema 在 algorithm=RS256 时**强制要求**
        # private_key 字段（dependencies.oneOf 的 required），而验签路径只用 public_key
        # （jwt-auth.lua 的 algorithm_handler 只取 keypair 的第一个返回值）。故这里填同一份
        # **公钥**：网关因此不持有任何可用于签发的密钥。data_plane 模式下 Admin API 关闭，
        # 插件的签发端点不可达，填错也无签发面。改动此处前请先读路线图 §8 的登记。
        echo "        private_key: |"
        indent_pem "$JWT_PUBLIC_KEY_FILE" "          "
    } > "$c_out"
    {
        echo "      jwt-auth:"
        echo "        cookie: $JWT_COOKIE"
    } > "$r_out"
    echo "[apisix-render] 网关 JWT 验签已启用（consumer=$JWT_CONSUMER alg=RS256）"
}


render_once() {
    # 片段文件用 mktemp：可猜的固定名（容器里 PID 稳定）让任何能写 /tmp 的进程有机会预置
    # 同名文件或符号链接，从而左右被内联进网关配置的内容；同时注册清理 trap，否则崩溃/失败
    # 返回时会把这些中间产物永久留在容器里。
    ssl_tmp="$(mktemp /tmp/lkm-apisix-ssls.XXXXXX)"
    jwt_c_tmp="$(mktemp /tmp/lkm-apisix-jwt-consumers.XXXXXX)"
    jwt_r_tmp="$(mktemp /tmp/lkm-apisix-jwt-route.XXXXXX)"
    trap 'rm -f "$ssl_tmp" "$jwt_c_tmp" "$jwt_r_tmp" "$OUT.tmp" "$OUT_CONFIG.tmp"' EXIT INT TERM
    ssl_block "$ssl_tmp"
    jwt_sections "$jwt_c_tmp" "$jwt_r_tmp"
    # 顺序：先展开标量/列表占位（sed），再整段替换多行占位（awk 读入文件）：
    # __SSL_SECTION__（证书）/ __JWT_CONSUMERS_SECTION__（网关验签消费者）/ __JWT_ROUTE_SECTION__（路由内插件）
    sed \
        -e "s|__COMMUNITY_HOSTS__|$(esc "$COMMUNITY_HOSTS")|g" \
        -e "s|__COMMUNITY_DOMAIN__|$(esc "$COMMUNITY_DOMAIN")|g" \
        -e "s|__COMMUNITY_ORIGINS__|$(esc "$COMMUNITY_ORIGINS")|g" \
        -e "s|__MAX_BODY_SIZE__|$(esc "$MAX_BODY_SIZE")|g" \
        -e "s|__BOT_MAX_BODY_SIZE__|$(esc "$BOT_MAX_BODY_SIZE")|g" \
        -e "s|__BOT_BASE_PATH__|$(esc "$BOT_BASE_PATH")|g" \
        -e "s|__UPSTREAM_SUFFIX__|$(esc "$UPSTREAM_SUFFIX")|g" \
        -e "s|__REDIS_MASTER__|$(esc "$REDIS_MASTER")|g" \
        "$SRC" | awk -v ssl="$ssl_tmp" -v jwtc="$jwt_c_tmp" -v jwtr="$jwt_r_tmp" '
        # 与下面 JWT 两个占位一致地容忍前导空白：模板一旦被缩进，标记匹配不到就会静默少掉
        # 整个 ssls 段（HTTPS 路由没有证书），而残留占位检查对 __SSL_SECTION__ 是豁免的
        /^[[:space:]]*# __SSL_SECTION__$/ {
            while ((getline line < ssl) > 0) print line
            close(ssl)
            next
        }
        /^# __JWT_CONSUMERS_SECTION__$/ {
            while ((getline line < jwtc) > 0) print line
            close(jwtc)
            next
        }
        /^[[:space:]]*# __JWT_ROUTE_SECTION__$/ {
            while ((getline line < jwtr) > 0) print line
            close(jwtr)
            next
        }
        { print }
    ' > "$OUT.tmp"
    # ② APISIX 自身配置：仅 DNS 解析一处随运行时变化（compose 内嵌 DNS / k8s CoreDNS）
    sed -e "s|__DNS_RESOLVER__|$DNS_RESOLVER|g" "$SRC_CONFIG" > "$OUT_CONFIG.tmp"
    # 占位未展开完 → 不覆盖上一版 good config（宁可保持旧配置，也不给 APISIX 送坏 YAML）。
    # 排除 __SSL_SECTION__：模板顶部注释里作为说明文字出现过（非独立占位行），会被带进产物。
    leftover="$(
        { grep -o '__[A-Z_]*__' "$OUT.tmp" | grep -v '^__SSL_SECTION__$' || true
          grep -o '__[A-Z_]*__' "$OUT_CONFIG.tmp" || true
        } | sort -u
    )"
    if [ -n "$leftover" ]; then
        echo "[apisix-render] ERROR 仍有未展开占位，保留上一版配置：" >&2
        printf '%s\n' "$leftover" >&2
        return 1
    fi
    # 产物校验：sed 失败（$SRC 缺失/不可读/被信号打断）时 awk 只见 EOF 并退出 0，而
    # `set -e` 在条件上下文（`if ! render_once …`）里被抑制——不校验就会把空文件覆盖
    # 到线上配置上。占位检查对空文件天然通过，故必须显式查非空 + 顶层键是否存在；
    # `ssls:` 一并查：__SSL_SECTION__ 是残留占位检查的豁免项，标记行匹配不到时会静默少掉整个 ssls 段。
    if [ ! -s "$OUT.tmp" ] || ! grep -q '^routes:' "$OUT.tmp" || ! grep -q '^ssls:' "$OUT.tmp"; then
        echo "[apisix-render] ERROR 路由产物为空或缺 routes:/ssls: 顶层键，保留上一版配置" >&2
        return 1
    fi
    if [ ! -s "$OUT_CONFIG.tmp" ] || ! grep -q '^apisix:' "$OUT_CONFIG.tmp"; then
        echo "[apisix-render] ERROR 网关自身配置为空或缺 apisix: 顶层键，保留上一版配置" >&2
        return 1
    fi
    # 就地覆盖（不用 mv）：APISIX 以单文件方式挂载该卷内文件，替换 inode 会导致容器内
    # 挂载仍指向旧文件；同 inode 写入才能被 APISIX 的 yaml provider 监测到 mtime 变化并 reload。
    cat "$OUT.tmp" > "$OUT"
    cat "$OUT_CONFIG.tmp" > "$OUT_CONFIG"
    echo "[apisix-render] rendered $(date -u +%Y-%m-%dT%H:%M:%SZ)"
}

input_fingerprint() {
    for watched in "$SRC" "$SRC_CONFIG" "$JWT_PUBLIC_KEY_FILE"; do
        [ -n "$watched" ] || continue
        if [ -r "$watched" ]; then cksum "$watched"; else printf '%s:missing\n' "$watched"; fi
    done
    for watched_domain in $DOMAINS; do
        for watched in "$CERT_ROOT/$watched_domain/fullchain.pem" "$CERT_ROOT/$watched_domain/privkey.pem"; do
            if [ -r "$watched" ]; then cksum "$watched"; else printf '%s:missing\n' "$watched"; fi
        done
    done
}

for d in $DOMAINS; do
    # 严格模式下缺证书是**部署错误**，必须硬失败：自签占位能骗过 APISIX 启动，
    # 但浏览器会报证书不受信，等于把配置错误留到用户侧。
    if [ "$REQUIRE_TLS" = "1" ]; then
        ensure_selfsigned "$d" || exit 1
    else
        ensure_selfsigned "$d"
    fi
done
initial_fingerprint=$(input_fingerprint)
# 先取退出码（`if ! render_once; then rc=$?` 里的 $? 是取反后的状态，会拿到 0）
render_rc=0
render_once || render_rc=$?
if [ "$render_rc" -ne 0 ]; then
    # 冷启动：展开失败时，只有在**没有**上一版 good config 可兜底的情况下才硬失败
    # （否则 APISIX 无配置可加载；有旧配置则沿用，等下一轮重试）。
    # 两个产物缺任一都算无兜底：APISIX 少 config.yaml 起不来，少 apisix.yaml 则无路由。
    if [ ! -s "$OUT" ] || [ ! -s "$OUT_CONFIG" ]; then
        exit "$render_rc"
    fi
fi

if [ "$RENDER_ONCE" = "1" ]; then
    # 一次性模式（测试/CI）如实透传：有旧配置兜底时上面不会退出，但「本轮渲染失败」这件事
    # 必须让调用方看得见，否则 RENDER_ONCE 的测试永远绿
    exit "$render_rc"
fi

previous=
[ "$render_rc" -ne 0 ] || previous=$initial_fingerprint
last_render=$(date +%s)
while :; do
    # Projected Secrets update their symlink targets without restarting a Pod.
    # Each gateway watches its own mounted certificate pair and JWT public key.
    sleep "$CERT_CHECK_INTERVAL"
    current=$(input_fingerprint)
    now=$(date +%s)
    if [ "$current" != "$previous" ] || [ "$((now - last_render))" -ge 21600 ]; then
        # 循环内不硬失败：证书可能在轮换窗口内短暂不可读，保留上一版配置等下一轮重试。
        for d in $DOMAINS; do ensure_selfsigned "$d" || true; done
        if render_once; then
            previous=$current
            last_render=$now
        fi
    fi
done
