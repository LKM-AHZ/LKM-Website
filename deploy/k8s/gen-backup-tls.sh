#!/bin/sh
# Internal backup TLS only. Production can supply the same Secret from its PKI.
set -eu
NS=${NAMESPACE:-lkm}
case "$NS" in
    ''|*[!a-z0-9-]*|-*|*-) echo 'invalid NAMESPACE' >&2; exit 1 ;;
esac
[ "${#NS}" -le 63 ] || { echo 'NAMESPACE too long' >&2; exit 1; }
umask 077
backup_tls_dir=$(mktemp -d)
trap 'rm -rf "$backup_tls_dir"' EXIT
openssl req -x509 -nodes -newkey rsa:2048 -days "${DAYS:-365}" \
    -keyout "$backup_tls_dir/key" -out "$backup_tls_dir/cert" \
    -subj '/CN=minio-backup' \
    -addext "subjectAltName=DNS:minio-backup,DNS:minio-backup.$NS,DNS:minio-backup.$NS.svc,DNS:minio-backup.$NS.svc.cluster.local" \
    >/dev/null 2>"$backup_tls_dir/openssl.log" || {
        cat "$backup_tls_dir/openssl.log" >&2
        exit 1
    }
# Generate everything before emitting the single Secret document.
printf 'apiVersion: v1\nkind: Secret\nmetadata:\n  name: lkm-minio-backup-tls\n  namespace: %s\n  labels:\n    app.kubernetes.io/part-of: lkm\ntype: kubernetes.io/tls\nstringData:\n' "$NS"
printf '  tls.crt: |\n'
sed 's/^/    /' "$backup_tls_dir/cert"
printf '  ca.crt: |\n'
sed 's/^/    /' "$backup_tls_dir/cert"
printf '  tls.key: |\n'
sed 's/^/    /' "$backup_tls_dir/key"
