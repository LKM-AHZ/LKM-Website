#!/bin/sh
set -eu
nginx -g 'daemon off;' &
master=$!
trap 'kill -QUIT "$master" 2>/dev/null || true; wait "$master" || true; exit 0' TERM INT
fingerprint() { sha256sum /etc/minio-backup-tls/tls.crt /etc/minio-backup-tls/tls.key; }
previous=$(fingerprint)
while kill -0 "$master" 2>/dev/null; do
    sleep 30 &
    wait $! || true
    current=$(fingerprint)
    if [ "$current" != "$previous" ] && nginx -t; then
        nginx -s reload
        previous=$current
    fi
done
wait "$master"
