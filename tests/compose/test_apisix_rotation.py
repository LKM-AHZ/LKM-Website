"""The running render sidecar must observe projected Secret replacements."""

import os
import signal
import subprocess
import time
from contextlib import suppress
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

pytestmark = pytest.mark.skipif(
    os.name == "nt", reason="render.sh 与 POSIX 进程组仅面向 Linux"
)


def test_certificate_projection_change_updates_running_gateway_renderer(tmp_path):
    for version in ("one", "two"):
        directory = tmp_path / version
        directory.mkdir()
        (directory / "fullchain.pem").write_text(f"certificate-{version}\n")
        (directory / "privkey.pem").write_text(f"private-key-{version}\n")
    domain = tmp_path / "community.example"
    domain.symlink_to(tmp_path / "one", target_is_directory=True)
    output = tmp_path / "apisix.yaml"
    process = subprocess.Popen([
        "sh", str(ROOT / "deploy/apisix/render.sh"),
    ], env={
        **os.environ, "APISIX_COMMUNITY_DOMAINS": "community.example",
        "APISIX_CERT_ROOT": str(tmp_path), "APISIX_OUT": str(output),
        "APISIX_OUT_CONFIG": str(tmp_path / "config.yaml"),
        "APISIX_SRC": str(ROOT / "deploy/apisix/apisix.yaml"),
        "APISIX_SRC_CONFIG": str(ROOT / "deploy/apisix/config.yaml"),
        "APISIX_RENDER_ONCE": "0", "APISIX_CERT_CHECK_INTERVAL": "1",
        "APISIX_JWT_PUBLIC_KEY_FILE": "",
    }, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)

    def wait_for(marker):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if output.exists() and marker in output.read_text():
                return
            assert process.poll() is None
            time.sleep(0.05)
        pytest.fail("running renderer did not load the projected certificate change")

    try:
        wait_for("certificate-one")
        replacement = tmp_path / "next-projection"
        replacement.symlink_to(tmp_path / "two", target_is_directory=True)
        replacement.replace(domain)
        wait_for("certificate-two")
        text = output.read_text()
        assert "private-key-two" in text and "certificate-one" not in text
    finally:
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGTERM)
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=2)
