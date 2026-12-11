"""Backup status survives a sidecar restart and never exports arbitrary text."""

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "backup_state", ROOT / "deploy/k8s/postgres/backup_state.py"
)
state = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(state)


def test_success_is_preserved_across_restarts_and_failed_attempts():
    current = state.transition({}, "role", 100, "f")
    current = state.transition(current, "start", 101)
    current = state.transition(current, "success", 120)
    current = state.transition(current, "restart", 130)
    assert current["last_success_timestamp_seconds"] == 120
    assert current["in_progress"] == 0 and current["role_known"] == 0
    current = state.transition(current, "start", 140)
    current = state.transition(current, "failure", 150)
    assert current["last_success_timestamp_seconds"] == 120
    assert current["last_attempt_timestamp_seconds"] == 140
    assert current["failures_total"] == 1


def test_restart_counts_an_interrupted_backup_once():
    current = state.transition({}, "start", 100)
    current = state.transition(current, "restart", 101)
    assert current["failures_total"] == 1
    assert state.transition(current, "restart", 102)["failures_total"] == 1


@pytest.mark.parametrize("role,primary,known", [("f", 1, 1), ("t", 0, 1), ("", 0, 0)])
def test_role_is_numeric_and_unknown_is_observable(role, primary, known):
    current = state.transition({}, "role", 100, role)
    assert current["primary"] == primary and current["role_known"] == known
    assert current["last_loop_timestamp_seconds"] == 100


def test_status_can_be_read_while_the_next_snapshot_is_staged(tmp_path):
    path = tmp_path / "status.json"
    current = state.transition({}, "success", 100)
    state.write(path, current)
    path.with_suffix(".pending").write_text('{"partially_written":')
    assert state.load(path)["last_success_timestamp_seconds"] == 100
    assert "lkm_pg_backup_last_success_timestamp_seconds 100" in state.metrics(path)


@pytest.mark.parametrize("raw", [
    "not-json", "[]", '{"primary":true}', '{"primary":-1}',
    '{"primary":"1\\nforged_metric 99"}',
])
def test_invalid_snapshot_is_visible_without_metric_injection(tmp_path, raw):
    path = tmp_path / "status.json"
    path.write_text(raw)
    assert state.metrics(path).endswith("lkm_pg_backup_status_valid 0\n")
    assert "forged_metric" not in state.metrics(path)


def test_retention_failure_does_not_erase_successful_backup(tmp_path):
    current = state.transition({}, "success", 100)
    current = state.transition(current, "retention-failure", 101)
    path = tmp_path / "status.json"
    state.write(path, current)
    assert json.loads(path.read_text())["last_success_timestamp_seconds"] == 100
    assert "lkm_pg_backup_retention_failures_total 1" in state.metrics(path)


def test_failed_archive_sample_keeps_last_values_but_marks_them_unavailable():
    current = state.archive_sample({}, ["12", "3", "100", "110"])
    assert current["archive_stats_valid"] == 1
    assert current["last_archive_failure_timestamp_seconds"] == 110
    missing = state.archive_sample(current, ["", "", "", ""])
    assert missing["archive_stats_valid"] == 0
    assert missing["archive_failures_total"] == 3
    assert missing["last_archive_success_timestamp_seconds"] == 100


def test_archive_output_cannot_inject_metric_lines():
    current = state.archive_sample({}, ["12", "3", "100", "110\ninjected 1"])
    assert current["archive_stats_valid"] == 0


def test_disk_space_reports_space_available_to_the_database_user(monkeypatch):
    monkeypatch.setattr(state.os, "statvfs", lambda _path: SimpleNamespace(
        f_blocks=100, f_bavail=5, f_frsize=4096,
    ))
    result = state.disk_metrics(Path("/pgdata"))
    assert "lkm_pg_data_volume_size_bytes 409600\n" in result
    assert "lkm_pg_data_volume_available_bytes 20480\n" in result
