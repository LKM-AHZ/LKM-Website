"""Persist non-secret backup status and export it as Prometheus text."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

FIELDS = (
    "last_success_timestamp_seconds", "last_attempt_timestamp_seconds",
    "last_loop_timestamp_seconds", "in_progress", "primary", "role_known",
    "failures_total", "retention_failures_total",
    "archive_stats_valid", "archived_wal_total", "archive_failures_total",
    "last_archive_success_timestamp_seconds", "last_archive_failure_timestamp_seconds",
)


def state_path() -> Path:
    return Path(os.environ.get(
        "LKM_PG_BACKUP_STATE_FILE", "/tmp/pgbackrest/backup-status.json"
    ))


def load(path: Path) -> dict[str, int]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("backup status is not an object")
    result = {}
    for key in FIELDS:
        value = raw.get(key, 0)
        if type(value) is not int or value < 0:
            raise ValueError("invalid numeric backup status")
        result[key] = value
    return result


def transition(state: dict[str, int], event: str, now: int, role: str = "") -> dict[str, int]:
    result = {field: state.get(field, 0) for field in FIELDS}
    result["last_loop_timestamp_seconds"] = now
    if event == "restart":
        result["failures_total"] += int(bool(result["in_progress"]))
        result["in_progress"] = 0
        result["role_known"] = result["primary"] = 0
        result["last_loop_timestamp_seconds"] = now
    elif event == "role":
        result["primary"] = int(role == "f")
        result["role_known"] = int(role in {"f", "t"})
        result["last_loop_timestamp_seconds"] = now
    elif event == "start":
        result["in_progress"] = 1
        result["last_attempt_timestamp_seconds"] = now
    elif event == "success":
        result["in_progress"] = 0
        result["last_success_timestamp_seconds"] = now
    elif event == "failure":
        result["in_progress"] = 0
        result["failures_total"] += 1
    elif event == "retention-failure":
        result["retention_failures_total"] += 1
    else:
        raise ValueError("unknown backup status event")
    return result


def write(path: Path, state: dict[str, int]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_suffix(".pending")
    pending.write_text(json.dumps(state), encoding="utf-8")
    pending.replace(path)


def archive_sample(state: dict[str, int], values: list[str]) -> dict[str, int]:
    result = {field: state.get(field, 0) for field in FIELDS}
    if len(values) != 4 or any(not v.isascii() or not v.isdigit() for v in values):
        result["archive_stats_valid"] = 0
        return result
    keys = (
        "archived_wal_total", "archive_failures_total",
        "last_archive_success_timestamp_seconds", "last_archive_failure_timestamp_seconds",
    )
    result.update(zip(keys, (int(value) for value in values)))
    result["archive_stats_valid"] = 1
    return result


def disk_metrics(path: Path) -> str:
    try:
        disk = os.statvfs(path)
    except OSError:
        return "lkm_pg_data_volume_stats_valid 0\n"
    return (
        "# TYPE lkm_pg_data_volume_stats_valid gauge\n"
        "lkm_pg_data_volume_stats_valid 1\n"
        "# TYPE lkm_pg_data_volume_size_bytes gauge\n"
        f"lkm_pg_data_volume_size_bytes {disk.f_blocks * disk.f_frsize}\n"
        "# TYPE lkm_pg_data_volume_available_bytes gauge\n"
        f"lkm_pg_data_volume_available_bytes {disk.f_bavail * disk.f_frsize}\n"
    )


def metrics(path: Path) -> str:
    try:
        state = load(path)
    except (OSError, ValueError):
        return "# TYPE lkm_pg_backup_status_valid gauge\nlkm_pg_backup_status_valid 0\n"
    lines = ["# TYPE lkm_pg_backup_status_valid gauge", "lkm_pg_backup_status_valid 1"]
    for field, value in state.items():
        kind = "counter" if field.endswith("_total") else "gauge"
        lines.extend((f"# TYPE lkm_pg_backup_{field} {kind}", f"lkm_pg_backup_{field} {value}"))
    return "\n".join(lines) + "\n"


def main() -> None:
    event, *args = sys.argv[1:]
    path = state_path()
    try:
        current = load(path)
    except (OSError, ValueError):
        current = {field: 0 for field in FIELDS}
    if event == "last-success":
        print(current["last_success_timestamp_seconds"])
    elif event == "archive":
        write(path, archive_sample(current, args))
    else:
        write(path, transition(current, event, int(time.time()), args[0] if args else ""))


if __name__ == "__main__":
    main()
