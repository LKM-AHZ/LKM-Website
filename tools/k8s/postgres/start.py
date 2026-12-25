"""Start Patroni explicitly, with separate first-bootstrap policy for kind."""

from __future__ import annotations

import copy
import os
from pathlib import Path

import yaml


def configure(template: dict, *, synchronous: str) -> dict:
    if synchronous not in {"true", "false"}:
        raise ValueError("LKM_PG_SYNCHRONOUS_MODE must be true or false")
    result = copy.deepcopy(template)
    dcs = result["bootstrap"]["dcs"]
    dcs["synchronous_mode"] = synchronous == "true"
    dcs["synchronous_mode_strict"] = synchronous == "true"
    return result


def main() -> None:
    source = Path("/etc/patroni/patroni.yaml")
    config = configure(
        yaml.safe_load(source.read_text()),
        synchronous=os.environ.get("LKM_PG_SYNCHRONOUS_MODE", "true"),
    )
    Path("/home/postgres/pgdata/data").mkdir(mode=0o700, parents=True, exist_ok=True)
    runtime = Path("/tmp/lkm-patroni.yaml")
    runtime.write_text(yaml.safe_dump(config), encoding="utf-8")
    runtime.chmod(0o600)
    # Patroni reads identity and credentials from PATRONI_* environment variables.
    # Do not serialize passwords into the ConfigMap or print the environment.
    os.execvp("patroni", ["patroni", str(runtime)])


if __name__ == "__main__":
    main()
