#!/usr/bin/env bash
#
# Two third-party mock servers for LKM-desktop UI work.
#
#   ./tools/mock/mock.sh prism           # schema-generated data (typed endpoints)
#   ./tools/mock/mock.sh record          # WireMock reverse-proxies the real backend
#   ./tools/mock/mock.sh replay          # WireMock replays the recording offline
#
# prism keeps serving http://127.0.0.1:4010. A small front server answers
# POST /graphql/v1 by executing the query against the real backend schema with
# mock resolvers (Prism alone would answer `null`), and proxies everything else
# to Prism on the next port (4011). Invalid queries fail validation instead of
# silently succeeding. prism also absorbs anything recorded by `record` as
# response examples, so untyped compat endpoints — and endpoints the contract
# omits entirely — serve the recorded real data instead of `{}` / 404.
#
# prism/replay: the desktop runs with
#
#   flutter run -d linux \
#     --dart-define=MOCK_EXTERNAL=true \
#     --dart-define=MOCK_SERVER_URL=http://127.0.0.1:4010
#
# (4010 for Prism, 8080 for WireMock replay). The fake signed-in session and
# loopback WebSocket stay active so the app boots without auth or the gateway.
#
# record: run the desktop normally (no MOCK_EXTERNAL), log in against the real
# backend through http://127.0.0.1:8080, and browse the screens you need. The
# recorded responses carry real credentials and content; recordings/ is
# gitignored for that reason.
#
# Env overrides: MOCK_PRISM_PORT, MOCK_WIREMOCK_PORT, MOCK_UPSTREAM.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
SPEC="$ROOT/LKM-service/tests/contracts/openapi.json"
CACHE="$ROOT/tools/mock/.cache"
GEN="$CACHE/openapi.mock.json"
RECORDINGS="$ROOT/tools/mock/recordings"

PRISM_PORT="${MOCK_PRISM_PORT:-4010}"
WIREMOCK_PORT="${MOCK_WIREMOCK_PORT:-8080}"
UPSTREAM="${MOCK_UPSTREAM:-http://127.0.0.1:8000}"
WIREMOCK_VERSION="3.13.1"
WIREMOCK_JAR="$CACHE/wiremock-standalone-$WIREMOCK_VERSION.jar"

usage() {
  sed -n '2,20p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
  exit 2
}

download_wiremock() {
  if [[ -f "$WIREMOCK_JAR" ]]; then
    return
  fi
  mkdir -p "$CACHE"
  echo "Downloading WireMock $WIREMOCK_VERSION ..."
  curl -fL --retry 3 \
    -o "$WIREMOCK_JAR" \
    "https://repo1.maven.org/maven2/org/wiremock/wiremock-standalone/$WIREMOCK_VERSION/wiremock-standalone-$WIREMOCK_VERSION.jar"
}

run_prism() {
  # Recorded responses (if any) become examples first, so untyped compat
  # endpoints serve real data instead of `{}`.
  if [[ -d "$RECORDINGS/mappings" ]]; then
    node "$ROOT/tools/mock/examples-from-recordings.mjs" \
      "$SPEC" "$RECORDINGS" "$CACHE/examples.json"
  else
    rm -f "$CACHE/examples.json"
  fi
  node "$ROOT/tools/mock/patch-spec.mjs" "$SPEC" "$GEN" "$CACHE/examples.json"

  # The real GraphQL schema is built by the backend code, so dump it from the
  # LKM-service venv instead of keeping a drifting copy in git.
  local service_py="$ROOT/LKM-service/.venv/bin/python"
  local gql_schema="$CACHE/graphql.mock.graphql"
  if [[ ! -x "$service_py" ]]; then
    echo "Need $service_py to dump the GraphQL schema — set up LKM-service first." >&2
    exit 1
  fi
  ( cd "$ROOT/LKM-service" && PYTHONPATH="$ROOT/LKM-auth" "$service_py" -c \
    'from app.api.graphql import build_schema; print(build_schema().as_str())' ) \
    > "$gql_schema"

  local prism_internal=$((PRISM_PORT + 1))
  echo "Mock front: http://127.0.0.1:$PRISM_PORT (GraphQL mocked, REST -> Prism :$prism_internal)"
  # Prism watches its working directory with chokidar. Starting it from the
  # two-file cache directory keeps that watch tiny; from the repo root it tries
  # to watch the whole tree and dies with ENOSPC on machines with a low inotify
  # limit.
  # --errors: a request/response that violates the contract is answered with an
  # error instead of a silently mocked success, so undeclared request bodies
  # and missing fields surface during development instead of being papered over.
  ( cd "$CACHE" && export CHOKIDAR_USEPOLLING=true CHOKIDAR_INTERVAL=1000 \
      && exec npx -y @stoplight/prism-cli@5.16.0 mock openapi.mock.json \
      --host 127.0.0.1 --port "$prism_internal" --errors ) &
  local prism_pid=$!
  trap 'kill '"$prism_pid"' 2>/dev/null' EXIT INT TERM
  local ready=false
  for _ in $(seq 1 80); do
    if ! kill -0 "$prism_pid" 2>/dev/null; then
      echo "Prism exited before becoming ready." >&2
      exit 1
    fi
    if curl -s --max-time 1 -o /dev/null "http://127.0.0.1:$prism_internal/"; then
      ready=true
      break
    fi
    sleep 0.25
  done
  if [[ "$ready" != true ]]; then
    echo "Prism did not become ready at :$prism_internal; stopping." >&2
    exit 1
  fi
  "$service_py" "$ROOT/tools/mock/graphql_mock.py" \
    --port "$PRISM_PORT" --upstream "http://127.0.0.1:$prism_internal" \
    --schema "$gql_schema"
}

run_record() {
  download_wiremock
  mkdir -p "$RECORDINGS"
  echo "WireMock recording http://127.0.0.1:$WIREMOCK_PORT -> $UPSTREAM"
  echo "Point the desktop at http://127.0.0.1:$WIREMOCK_PORT and browse the screens."
  exec java -jar "$WIREMOCK_JAR" \
    --port "$WIREMOCK_PORT" \
    --bind-address 127.0.0.1 \
    --proxy-all="$UPSTREAM" \
    --record-mappings \
    --root-dir "$RECORDINGS"
}

run_replay() {
  download_wiremock
  if [[ ! -d "$RECORDINGS/mappings" ]]; then
    echo "No recording at $RECORDINGS/mappings — run '$0 record' first." >&2
    exit 1
  fi
  echo "WireMock replay: http://127.0.0.1:$WIREMOCK_PORT (recordings: $RECORDINGS)"
  exec java -jar "$WIREMOCK_JAR" \
    --port "$WIREMOCK_PORT" \
    --bind-address 127.0.0.1 \
    --root-dir "$RECORDINGS"
}

case "${1:-}" in
  prism) run_prism ;;
  record) run_record ;;
  replay) run_replay ;;
  *) usage ;;
esac
