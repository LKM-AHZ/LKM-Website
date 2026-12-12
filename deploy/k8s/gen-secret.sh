#!/bin/sh
# 从已注入的环境变量生成 k8s Secret；本地开发可回退根仓库 .env（不落盘、不进 git）。
#
# 为什么用脚本而不是提交一份 Secret YAML：Secret 的键集与 compose 的变量名高度重叠但
# 并非一一对应（如 LKM_S3_SECRET_KEY 只是 MINIO_ROOT_PASSWORD 的别名），提交一份 YAML
# 会随之腐烂成「第二真相源」。生产用 Infisical CLI 注入环境变量，.env 仅供本地开发。
#
# 用法：
#   sh deploy/k8s/gen-secret.sh                     # 输出到 stdout，人工管道 apply
#   sh deploy/k8s/gen-secret.sh | kubectl apply -f -
#   NAMESPACE=lkm sh deploy/k8s/gen-secret.sh | kubectl -n lkm apply -f -
#   # 先干跑自检（能挡住 YAML 转义/键名类错误，真正 apply 前建议跑一次）：
#   sh deploy/k8s/gen-secret.sh | kubectl apply --dry-run=client -f -
#
# 输出含明文密钥：要落盘请自己收紧权限（重定向文件是**父 shell** 建的，脚本内 umask 管不到）：
#   umask 077 && sh deploy/k8s/gen-secret.sh > k8s-secret.yaml
#
# 前置：环境变量或根目录 .env 需已按 .env.example 配齐（两个主密钥、POSTGRES_PASSWORD、
# MINIO_ROOT_PASSWORD、LKM_AUTH_HTTP_TOKEN 必填；下面 require() 会逐个断言）。
# 另需先生成 RS256 密钥对（deploy/jwt/gen-keys.sh）：服务只签发/接受 RS256，缺密钥即退出。
set -eu

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
ENV_FILE="${ENV_FILE:-$ROOT/.env}"
NS="${NAMESPACE:-lkm}"

if [ ! -f "$ENV_FILE" ]; then
    echo "找不到 $ENV_FILE —— 请先从 .env.example 复制并填值" >&2
    exit 1
fi

# 只读取需要的键；不 source 整个 .env（避免 .env 里任意命令被执行）。
get() {
    # get KEY [default]；Infisical CLI 注入值优先，缺失才读 .env。
    key="$1"
    def="${2-}"
    injected="$(printenv "$key" 2>/dev/null || true)"
    if [ -n "$injected" ]; then
        printf '%s' "$injected"
        return
    fi
    # 取 .env 中最后一次赋值，去掉行内注释与首尾空白/引号
    line="$(sed -n "s/^[[:space:]]*${key}[[:space:]]*=//p" "$ENV_FILE" | tail -1)"
    line="$(printf '%s' "$line" | sed 's/^[[:space:]]*//; s/[[:space:]]*$//')"
    case "$line" in
        # 整段被对称引号包裹 → 引号内一律是值，`#` 不剥成注释（`"abc#def"` 的 `#` 合法）
        \"*\") line="$(printf '%s' "$line" | sed 's/^"//; s/"$//')" ;;
        \'*\') line="$(printf '%s' "$line" | sed "s/^'//; s/'\$//")" ;;
        *)
            # 未加引号：只有「空白 + #」才是行内注释（`abc#def` 是值，与 compose 的 .env 口径一致）
            line="$(printf '%s' "$line" | sed 's/[[:space:]][[:space:]]*#.*$//; s/[[:space:]]*$//')"
            # 剥完注释后若剩下 `"值"` 形式，再去一次引号（`KEY="v" # 注释` 这种写法）
            case "$line" in
                \"*\") line="$(printf '%s' "$line" | sed 's/^"//; s/"$//')" ;;
                \'*\') line="$(printf '%s' "$line" | sed "s/^'//; s/'\$//")" ;;
            esac
            ;;
    esac
    if [ -z "$line" ]; then printf '%s' "$def"; else printf '%s' "$line"; fi
}

# YAML 双引号标量转义：不转义时值里的 `\` 会被 YAML 当转义引导符、`"` 会提前闭合标量，
# 写出的 Secret 会被静默改写（甚至 kubectl 解析失败）
yaml_dq() { printf '%s' "$1" | sed 's/\\/\\\\/g; s/"/\\"/g'; }

# 取 .env 值 → YAML 标量内容（get 的输出只有一行，故无需处理换行）
get_dq() { yaml_dq "$(get "$1" "${2-}")"; }

# 可选组件凭据：缺配置时先告警再落回占位值。占位值是「看起来像密钥」的字符串，
# 静默写进集群 Secret 会让 change-me 变成线上真实凭据，故必须留痕
get_dq_opt() {
    v="$(get "$1")"
    if [ -n "$v" ]; then
        yaml_dq "$v"
    else
        echo "[gen-secret] 警告：$1 未在环境变量/.env 配置，将写入占位值 '$2'（启用该组件前请改为强随机）" >&2
        yaml_dq "$2"
    fi
}

require() {
    if [ -z "$(get "$1")" ]; then
        echo "必填项 $1 在 $ENV_FILE 中缺失或为空" >&2
        exit 1
    fi
}

for k in LKM_TOTP_ENCRYPTION_KEY LKM_VERIFICATION_CODE_PEPPER \
         LKM_AUTH_HTTP_TOKEN POSTGRES_PASSWORD MINIO_ROOT_PASSWORD \
         LKM_TINODE_API_KEY_SALT LKM_TINODE_TOKEN_KEY LKM_TINODE_UID_KEY \
         LKM_TINODE_AUTH_TOKEN; do
    require "$k"
done

PG_USER="$(get POSTGRES_USER lkm)"
MINIO_USER="$(get MINIO_ROOT_USER lkmadmin)"

# python3 仅用标准库。先验证后输出，防止半份凭据被管道 apply。
RABBITMQ_USER="$(get RABBITMQ_DEFAULT_USER lkm)"
RABBITMQ_PASSWORD="$(get RABBITMQ_DEFAULT_PASS)"
RABBITMQ_URL="$(get LKM_RABBITMQ_URL)"
MESSAGE_BUS="$(get LKM_MESSAGE_BUS pulsar)"
rabbitmq_credentials() {
    LKM_K8S_RABBITMQ_NAMESPACE="$NS" \
    LKM_K8S_RABBITMQ_USER="$RABBITMQ_USER" \
    LKM_K8S_RABBITMQ_PASSWORD="$RABBITMQ_PASSWORD" \
    LKM_K8S_RABBITMQ_URL="$RABBITMQ_URL" \
    LKM_K8S_MESSAGE_BUS="$MESSAGE_BUS" \
        python3 "$ROOT/deploy/k8s/rabbitmq_credentials.py" "$1"
}
rabbitmq_credentials validate

# RS256 密钥 PEM（由 deploy/jwt/gen-keys.sh 生成；可用 *_PATH 覆盖）。
JWT_PUB_FILE="${JWT_PUBLIC_KEY_PATH:-$ROOT/deploy/jwt/keys/jwt-public.pem}"
JWT_PRIV_FILE="${JWT_PRIVATE_KEY_PATH:-$ROOT/deploy/jwt/keys/jwt-private.pem}"

# RS256-only：密钥对为硬前置（服务不再有 HS256 对称降级）。在**输出任何 YAML 之前**就校验，
# 避免把半份 Secret 灌进 kubectl（管道逐文档 apply，缺公钥的那份会先被应用）。
if [ ! -f "$JWT_PUB_FILE" ] || [ ! -f "$JWT_PRIV_FILE" ]; then
    echo "[gen-secret] 缺少 RS256 密钥：需 $JWT_PRIV_FILE 与 $JWT_PUB_FILE" >&2
    echo "[gen-secret] 服务只签发/接受 RS256，请先跑 sh deploy/jwt/gen-keys.sh" >&2
    exit 1
fi

jwt_public_block() {
    [ -f "$JWT_PUB_FILE" ] || return 0
    printf '  LKM_JWT_PUBLIC_KEY: |\n'
    sed 's/^/    /' "$JWT_PUB_FILE"
}

# HarmonyOS Push Kit 服务账号私钥是多行 PEM。get() 按单行解析 .env，双引号里的
# \n 也不会还原成换行，故私钥只从进程环境（Infisical 注入）或 PEM 文件读取。
huawei_push_block() {
    v="$(printenv LKM_HUAWEI_PUSH_PRIVATE_KEY 2>/dev/null || true)"
    key_path="${LKM_HUAWEI_PUSH_PRIVATE_KEY_PATH:-$(get LKM_HUAWEI_PUSH_PRIVATE_KEY_PATH)}"
    if [ -z "$v" ] && [ -n "$key_path" ]; then
        if [ -f "$key_path" ]; then
            v="$(cat "$key_path")"
        else
            echo "[gen-secret] 警告：LKM_HUAWEI_PUSH_PRIVATE_KEY_PATH 指向的文件不存在：$key_path" >&2
        fi
    fi
    if [ -z "$v" ]; then
        if [ "$(get LKM_HUAWEI_PUSH_ENABLED false)" = "true" ]; then
            echo "[gen-secret] 警告：LKM_HUAWEI_PUSH_ENABLED=true 但未提供私钥（环境变量或 *_PATH 文件），Pod 将启动校验失败" >&2
        fi
        return 0
    fi
    printf '  LKM_HUAWEI_PUSH_PRIVATE_KEY: |\n'
    printf '%s\n' "$v" | sed 's/^/    /'
}

# Secret 的键集 = 应用/中间件消费的全部敏感项。POSTGRES_PASSWORD 与 LKM_DB_PASSWORD 等
# 同值多键是刻意的：让各 Pod 直接 envFrom 这一张表即可，不必在 Deployment 里到处写
# secretKeyRef 做逐键映射（少一层易漏的间接）。
# 输出含明文密钥：非终端（管道/重定向）时提醒一句 —— 重定向文件由父 shell 以调用方的
# umask 创建，脚本内 umask 对它无效（本脚本自身也不建任何文件），故不写 umask 以免给出错觉
if [ ! -t 1 ]; then
    echo "[gen-secret] 注意：stdout 不是终端，输出含明文密钥；重定向到文件请自行 umask 077" >&2
fi

# Validate optional files before emitting any document into a kubectl pipe.
FCM_FILE="$(get LKM_FCM_SERVICE_ACCOUNT_FILE)"
APNS_FILE="$(get LKM_APNS_PRIVATE_KEY_FILE)"
if [ -n "$FCM_FILE" ] || [ -n "$APNS_FILE" ]; then
    if [ ! -r "$FCM_FILE" ] || [ ! -r "$APNS_FILE" ]; then
        echo '[gen-secret] chat push requires readable FCM and APNs credential files' >&2
        exit 1
    fi
fi

# LiveKit（可选）：SFU 用官方合成键 LIVEKIT_KEYS，backend 用分开的 key/secret 签发 token。
LIVEKIT_API_KEY="$(get LKM_LIVEKIT_API_KEY)"
LIVEKIT_API_SECRET="$(get LKM_LIVEKIT_API_SECRET)"
if [ -n "${LIVEKIT_API_KEY}${LIVEKIT_API_SECRET}" ] && \
    { [ -z "$LIVEKIT_API_KEY" ] || [ -z "$LIVEKIT_API_SECRET" ]; }; then
    echo "[gen-secret] 警告：LiveKit 只配了 key/secret 之一，通话将不可用（两把须同时提供）" >&2
fi

cat <<YAML
apiVersion: v1
kind: Secret
metadata:
  name: lkm-secrets
  namespace: $NS
  labels:
    app.kubernetes.io/part-of: lkm
type: Opaque
stringData:
  LKM_TOTP_ENCRYPTION_KEY: "$(get_dq LKM_TOTP_ENCRYPTION_KEY)"
  LKM_VERIFICATION_CODE_PEPPER: "$(get_dq LKM_VERIFICATION_CODE_PEPPER)"
  LKM_AUTH_HTTP_TOKEN: "$(get_dq LKM_AUTH_HTTP_TOKEN)"
  LKM_TINODE_API_KEY_SALT: "$(get_dq LKM_TINODE_API_KEY_SALT)"
  LKM_TINODE_TOKEN_KEY: "$(get_dq LKM_TINODE_TOKEN_KEY)"
  LKM_TINODE_UID_KEY: "$(get_dq LKM_TINODE_UID_KEY)"
  LKM_APNS_KEY_ID: "$(get_dq LKM_APNS_KEY_ID)"
  LKM_APNS_TEAM_ID: "$(get_dq LKM_APNS_TEAM_ID)"
  LKM_APNS_BUNDLE_ID: "$(get_dq LKM_APNS_BUNDLE_ID)"
  LKM_APNS_SANDBOX: "$(get_dq LKM_APNS_SANDBOX false)"
  LKM_CENTRIFUGO_TOKEN_SECRET: "$(get_dq LKM_CENTRIFUGO_TOKEN_SECRET)"
  LKM_CENTRIFUGO_SUBSCRIPTION_SECRET: "$(get_dq LKM_CENTRIFUGO_SUBSCRIPTION_SECRET)"
  LKM_CENTRIFUGO_API_KEY: "$(get_dq LKM_CENTRIFUGO_API_KEY)"
  LKM_CENTRIFUGO_WEBHOOK_SECRET: "$(get_dq LKM_CENTRIFUGO_WEBHOOK_SECRET)"
  LKM_TINODE_AUTH_TOKEN: "$(get_dq LKM_TINODE_AUTH_TOKEN)"
  # LiveKit（可选组件）：backend 用分开的键，SFU 用官方 key: secret 单值格式。
  LKM_LIVEKIT_API_KEY: "$(yaml_dq "$LIVEKIT_API_KEY")"
  LKM_LIVEKIT_API_SECRET: "$(yaml_dq "$LIVEKIT_API_SECRET")"
  LIVEKIT_KEYS: "$(yaml_dq "$LIVEKIT_API_KEY"): $(yaml_dq "$LIVEKIT_API_SECRET")"
  LKM_GITHUB_CLIENT_SECRET: "$(get_dq LKM_GITHUB_CLIENT_SECRET)"
  LKM_SEARCH_MEILI_API_KEY: "$(get_dq LKM_SEARCH_MEILI_API_KEY)"
  LKM_SEARCH_OPENSEARCH_PASSWORD: "$(get_dq LKM_SEARCH_OPENSEARCH_PASSWORD)"
  LKM_PREFECT_API_TOKEN: "$(get_dq LKM_PREFECT_API_TOKEN)"
  POSTGRES_USER: "$(yaml_dq "$PG_USER")"
  POSTGRES_PASSWORD: "$(get_dq POSTGRES_PASSWORD)"
  LKM_DB_PASSWORD: "$(get_dq POSTGRES_PASSWORD)"
  LKM_AUTH_DB_PASSWORD: "$(get_dq POSTGRES_PASSWORD)"
  MINIO_ROOT_USER: "$(yaml_dq "$MINIO_USER")"
  MINIO_ROOT_PASSWORD: "$(get_dq MINIO_ROOT_PASSWORD)"
  LKM_S3_ACCESS_KEY: "$(yaml_dq "$MINIO_USER")"
  LKM_S3_SECRET_KEY: "$(get_dq MINIO_ROOT_PASSWORD)"
  # RabbitMQ overlay 专用；默认空值不影响 Pulsar base。
$(rabbitmq_credentials application)
  # 检索引擎：未配则不出值，search.yaml 的 secretKeyRef 是 optional=true
  SEARCH_MEILI_API_KEY: "$(get_dq LKM_SEARCH_MEILI_API_KEY)"
  CLICKHOUSE_USER: "$(get_dq CLICKHOUSE_USER lkm)"
  CLICKHOUSE_PASSWORD: "$(get_dq_opt CLICKHOUSE_PASSWORD change-me-clickhouse)"
  PREFECT_DB_PASSWORD: "$(get_dq_opt PREFECT_DB_PASSWORD change-me-prefect-db)"
  LKM_GRAFANA_ADMIN_PASSWORD: "$(get_dq_opt LKM_GRAFANA_ADMIN_PASSWORD change-me-grafana)"
  # bot 面板初始密码（可选组件）。**不 require**：未配就不出这个键，bot 的
  # secretKeyRef 是 optional=true → Pod 照常起，面板自生成随机密码打到日志。
  LKM_BOT_DATABASE_URL: "$(get_dq LKM_BOT_DATABASE_URL)"
  LKM_BOT_DB_PASSWORD: "$(get_dq LKM_BOT_DB_PASSWORD)"
  LKM_BOT_DASHBOARD_JWT_SECRET: "$(get_dq LKM_BOT_DASHBOARD_JWT_SECRET)"
  LKM_BOT_DASHBOARD_PASSWORD: "$(get_dq LKM_BOT_DASHBOARD_PASSWORD)"
  # bot → backend 服务身份（媒体入库 / 读文件库）。**不 require**：未配就不出键，
  # backend 与 lkmbot 的 secretKeyRef 都是 optional → 内部文件面关闭、媒体回落本地。
  # 与 LKM_BOT_ADMIN_API_KEY（后端→bot 方向）是两把独立密钥，勿互相复用。
  LKM_BOT_INTERNAL_TOKEN: "$(get_dq LKM_BOT_INTERNAL_TOKEN)"
  # SigNoz UI 自身会话签名密钥（非应用 JWT）。独立键，勿再借用应用密钥。
  LKM_SIGNOZ_JWT_SECRET: "$(get_dq_opt LKM_SIGNOZ_JWT_SECRET change-me-signoz-ui)"
  # HarmonyOS Push Kit v3（可选；默认关闭）。私钥由 huawei_push_block 以多行块输出。
  LKM_HUAWEI_PUSH_ENABLED: "$(get_dq LKM_HUAWEI_PUSH_ENABLED false)"
  LKM_HUAWEI_PUSH_PROJECT_ID: "$(get_dq LKM_HUAWEI_PUSH_PROJECT_ID)"
  LKM_HUAWEI_PUSH_KEY_ID: "$(get_dq LKM_HUAWEI_PUSH_KEY_ID)"
  LKM_HUAWEI_PUSH_SUB_ACCOUNT: "$(get_dq LKM_HUAWEI_PUSH_SUB_ACCOUNT)"
  LKM_HUAWEI_PUSH_CATEGORY: "$(get_dq LKM_HUAWEI_PUSH_CATEGORY SUBSCRIPTION)"
  LKM_HUAWEI_PUSH_TEST_MESSAGE: "$(get_dq LKM_HUAWEI_PUSH_TEST_MESSAGE false)"
$(huawei_push_block)
$(jwt_public_block)
YAML

# ── externalSecret 需要同源 username/password/default_user.conf。
#    无 RabbitMQ 凭据时不输出此 Secret，Pulsar/kind 不需要它。
rabbitmq_credentials operator

# ── RS256/JWKS：公钥并入 lkm-secrets（非机密，各 Pod 都要能验签）；私钥单独成
#    Secret `lkm-jwt-signing`，**只**给 auth（签发方）。RS256-only 下密钥对为硬前置，
#    其存在性已在文件开头校验（缺则 exit 1），故这里无条件产出。
#    多文档须显式 `---` 分隔，否则它会被并进上一个文档（键重复 → kubectl 报错）
cat <<YAML

---
apiVersion: v1
kind: Secret
metadata:
  name: lkm-jwt-signing
  namespace: $NS
  labels:
    app.kubernetes.io/part-of: lkm
type: Opaque
stringData:
  LKM_JWT_PRIVATE_KEY: |
$(sed 's/^/    /' "$JWT_PRIV_FILE")
YAML

# Optional chat push file Secret. File contents never enter source-controlled YAML.
if [ -n "$FCM_FILE" ] || [ -n "$APNS_FILE" ]; then
    cat <<YAML
---
apiVersion: v1
kind: Secret
metadata:
  name: lkm-chat-push
  namespace: $NS
type: Opaque
data:
  fcm.json: $(base64 < "$FCM_FILE" | tr -d '\n')
  apns.p8: $(base64 < "$APNS_FILE" | tr -d '\n')
YAML
fi
