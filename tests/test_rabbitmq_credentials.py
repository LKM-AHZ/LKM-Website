"""Credential generation must keep broker, application and scaler in agreement."""

import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest
import yaml

from deploy.k8s.rabbitmq_credentials import (
    application_lines,
    build_credentials,
    operator_secret,
)

ROOT = Path(__file__).resolve().parents[1]


def test_one_credential_pair_generates_all_consumers():
    password = "a@b:c/d%+="
    values = build_credentials("lkm", password, "")
    url = urlsplit(values["url"])
    assert unquote(url.username) == "lkm"
    assert unquote(url.password) == password
    assert unquote(url.path[1:]) == "/"
    app = yaml.safe_load(application_lines(values))
    broker = operator_secret(values, "lkm")["stringData"]
    assert app["RABBITMQ_DEFAULT_USER"] == broker["username"]
    assert app["RABBITMQ_DEFAULT_PASS"] == broker["password"] == password
    assert broker["default_user.conf"] == f"default_user = lkm\ndefault_pass = {password}\n"


def test_existing_matching_url_preserves_connection_options():
    url = "amqp://lkm:pass@rabbitmq.lkm.svc.cluster.local:5672/%2F?heartbeat=30"
    assert build_credentials("lkm", "pass", url)["url"] == url


@pytest.mark.parametrize("url", [
    "amqp://lkm:other@rabbitmq:5672/",
    "amqp://other:pass@rabbitmq:5672/",
    "amqp://lkm:pass@external.example:5672/",
    "amqp://lkm:pass@rabbitmq:5672/other-vhost",
    "amqps://lkm:pass@rabbitmq:5671/",
    "amqp://lkm:pass@rabbitmq:invalid/",
    "amqp://lkm:pass@rabbitmq:5672/#fragment",
    "amqp://lkm:pa\nss@rabbitmq:5672/",
])
def test_conflicting_url_is_rejected_without_disclosing_it(url):
    with pytest.raises(ValueError) as error:
        build_credentials("lkm", "pass", url)
    assert url not in str(error.value)


@pytest.mark.parametrize("password", ["", "a\nb", "a\rb", "a b", "a#b", 'a"b', "a\\b"])
def test_broker_config_cannot_receive_ambiguous_values(password):
    with pytest.raises(ValueError):
        build_credentials("lkm", password, "", required=True)


def test_pulsar_can_omit_rabbitmq_secrets():
    values = build_credentials("lkm", "", "")
    assert values["url"] == ""
    assert operator_secret(values, "lkm") is None


def test_invalid_credentials_emit_no_partial_secret():
    result = subprocess.run([
        sys.executable, str(ROOT / "deploy/k8s/rabbitmq_credentials.py"), "operator",
    ], capture_output=True, text=True, env={
        **os.environ, "LKM_K8S_RABBITMQ_USER": "lkm",
        "LKM_K8S_RABBITMQ_PASSWORD": "secret-with-#",
        "LKM_K8S_RABBITMQ_URL": "", "LKM_K8S_MESSAGE_BUS": "rabbitmq",
    })
    assert result.returncode != 0
    assert result.stdout == ""
    assert "secret-with-#" not in result.stderr


@pytest.mark.skipif(os.name == "nt", reason="gen-secret.sh 仅面向 Linux")
@pytest.mark.parametrize("conflict", [False, True])
def test_shell_generator_preserves_credential_agreement(tmp_path, conflict):
    env_file = tmp_path / "empty.env"
    env_file.write_text("")
    public = tmp_path / "public.pem"
    private = tmp_path / "private.pem"
    public.write_text("test-public-key\n")
    private.write_text("test-private-key\n")
    required = (
        "LKM_TOTP_ENCRYPTION_KEY", "LKM_VERIFICATION_CODE_PEPPER",
        "LKM_AUTH_HTTP_TOKEN", "POSTGRES_PASSWORD", "MINIO_ROOT_PASSWORD",
        "LKM_CENTRIFUGO_TOKEN_SECRET", "LKM_CENTRIFUGO_SUBSCRIPTION_SECRET",
        "LKM_CENTRIFUGO_API_KEY",
    )
    result = subprocess.run([
        "sh", str(ROOT / "deploy/k8s/gen-secret.sh"),
    ], capture_output=True, text=True, env={
        **os.environ, **{key: "test-value" for key in required},
        "ENV_FILE": str(env_file), "NAMESPACE": "lkm",
        "JWT_PUBLIC_KEY_PATH": str(public), "JWT_PRIVATE_KEY_PATH": str(private),
        "LKM_MESSAGE_BUS": "rabbitmq", "RABBITMQ_DEFAULT_USER": "lkm",
        "RABBITMQ_DEFAULT_PASS": "a@b:c/d%+=",
        "LKM_RABBITMQ_URL": "amqp://lkm:wrong@rabbitmq:5672/" if conflict else "",
    })
    if conflict:
        assert result.returncode != 0
        assert result.stdout == ""
        assert "wrong" not in result.stderr
        return
    assert result.returncode == 0, result.stderr
    secrets = {s["metadata"]["name"]: s["stringData"]
               for s in yaml.safe_load_all(result.stdout)}
    app, broker = secrets["lkm-secrets"], secrets["rabbitmq-user"]
    assert app["RABBITMQ_DEFAULT_PASS"] == broker["password"] == "a@b:c/d%+="
    assert unquote(urlsplit(app["LKM_RABBITMQ_URL"]).password) == broker["password"]
    assert "default_pass = a@b:c/d%+=" in broker["default_user.conf"]
