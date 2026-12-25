"""Regression cases for bootstrap policy and shell callback failures."""

import importlib.util
import os
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "tools/k8s/postgres"
MANIFESTS = ROOT / "deploy/k8s/postgres"

pytestmark = pytest.mark.skipif(
    os.name == "nt", reason="bash 引导脚本仅面向 Linux"
)


def test_kind_disables_strict_sync_without_mutating_production_template():
    spec = importlib.util.spec_from_file_location("postgres_start", SCRIPTS / "start.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    template = yaml.safe_load((MANIFESTS / "patroni.yaml").read_text())
    local = module.configure(template, synchronous="false")
    prod = module.configure(template, synchronous="true")
    assert local["bootstrap"]["dcs"]["synchronous_mode"] is False
    assert local["bootstrap"]["dcs"]["synchronous_mode_strict"] is False
    assert prod["bootstrap"]["dcs"]["synchronous_mode_strict"] is True
    assert template["bootstrap"]["dcs"]["synchronous_mode"] is True
    with pytest.raises(ValueError):
        module.configure(template, synchronous="typo")


@pytest.mark.parametrize("failure", [False, True])
def test_bootstrap_passes_sql_via_stdin_and_propagates_failure(tmp_path, failure):
    fake = tmp_path / "psql"
    fake.write_text(
        '#!/bin/sh\nprintf "%s\\n" "$@" >> "$BOOT_LOG.args"\n'
        'cat >> "$BOOT_LOG.sql"\nexit "${BOOT_FAIL:-0}"\n'
    )
    fake.chmod(0o755)
    log = tmp_path / "bootstrap"
    result = subprocess.run([
        "bash", str(SCRIPTS / "post_bootstrap.sh"),
    ], env={
        **os.environ, "PATH": str(tmp_path) + os.pathsep + os.environ["PATH"],
        "LKM_DB_PASSWORD": "a'quoted-test-password", "BOOT_LOG": str(log),
        "BOOT_FAIL": "5" if failure else "0",
    }, capture_output=True, text=True)
    assert result.returncode == (5 if failure else 0)
    sql = Path(str(log) + ".sql").read_text()
    assert "ALTER ROLE lkm PASSWORD :'pwd'" in sql
    assert "\\gexec" in sql
    assert "a'quoted-test-password" not in sql
    args = Path(str(log) + ".args").read_text()
    assert ("CREATE EXTENSION" in args) is not failure


def test_failed_backup_retries_instead_of_waiting_a_day(tmp_path):
    scripts = {
        "date": '#!/bin/sh\necho 100000\n',
        "psql": '#!/bin/sh\necho f\n',
        "sleep": (
            '#!/bin/sh\nn=$(cat "$BACKUP_LOG.sleep" 2>/dev/null || echo 0)\n'
            'n=$((n+1)); echo "$n" > "$BACKUP_LOG.sleep"\n'
            '[ "$n" -lt 2 ] || kill -TERM "$PPID"\nexit 0\n'
        ),
        "pgbackrest": (
            '#!/bin/sh\necho "$*" >> "$BACKUP_LOG"\n'
            'case "$*" in *"backup --type=full"*)\n'
            'n=$(cat "$BACKUP_LOG.count" 2>/dev/null || echo 0)\n'
            'n=$((n+1)); echo "$n" > "$BACKUP_LOG.count"\n'
            '[ "$n" -gt 1 ] || exit 1;; esac\n'
        ),
    }
    for name, source in scripts.items():
        path = tmp_path / name
        path.write_text(source)
        path.chmod(0o755)
    log = tmp_path / "backup.log"
    result = subprocess.run([
        "bash", str(SCRIPTS / "backup.sh"),
    ], env={
        **os.environ, "PATH": str(tmp_path) + os.pathsep + os.environ["PATH"],
        "BACKUP_LOG": str(log),
        "LKM_PG_BACKUP_STATE_FILE": str(tmp_path / "backup-status.json"),
    }, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0
    commands = log.read_text()
    assert commands.count("backup --type=full") == 2
    assert commands.count(" expire") == 1
