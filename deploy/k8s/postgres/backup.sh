#!/bin/bash
set -euo pipefail
export PGHOST=/var/run/postgresql PGUSER=postgres PGDATABASE=postgres PGCONNECT_TIMEOUT=5
cfg=/etc/pgbackrest/pgbackrest.conf
state_script="$(dirname "$0")/backup_state.py"
state() {
    # Telemetry errors must not stop database backups.
    python3 "$state_script" "$@" || echo '[pgbackrest] cannot record backup status' >&2
}
state restart
last_backup=$(python3 "$state_script" last-success 2>/dev/null || echo 0)
child=
stop() {
    if [ -n "$child" ]; then
        kill -TERM "$child" 2>/dev/null || true
        wait "$child" 2>/dev/null || true
    fi
    exit 0
}
trap stop TERM INT
run() {
    "$@" &
    child=$!
    local rc=0
    wait "$child" || rc=$?
    child=
    return "$rc"
}
while true; do
    now=$(date +%s)
    # Recheck role every minute instead of sleeping a day after a successful
    # backup. A new primary must be able to resume the schedule after failover.
    sample=$(PGOPTIONS='-c statement_timeout=5000' psql -X -At -F '|' -c \
        "SELECT pg_is_in_recovery(), archived_count, failed_count,
         COALESCE(EXTRACT(EPOCH FROM last_archived_time)::bigint, 0),
         COALESCE(EXTRACT(EPOCH FROM last_failed_time)::bigint, 0)
         FROM pg_stat_archiver" 2>/dev/null || true)
    IFS='|' read -r role archived failed archived_at failed_at <<< "$sample"
    state role "$role"
    state archive "$archived" "$failed" "$archived_at" "$failed_at"
    if [ "$role" = f ] && [ "$((now - last_backup))" -ge 86400 ]; then
        state start
        if run pgbackrest --stanza=lkm --config="$cfg" stanza-create && \
           run pgbackrest --stanza=lkm --config="$cfg" backup --type=full; then
            last_backup=$(date +%s)
            state success
            if ! run pgbackrest --stanza=lkm --config="$cfg" expire; then
                echo '[pgbackrest] retention cleanup failed' >&2
                state retention-failure
            fi
        else
            echo '[pgbackrest] backup failed; will retry after role check' >&2
            state failure
        fi
    fi
    run sleep 60
done
