"""Build the broker Secret and application URL from the same credentials."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from urllib.parse import quote, unquote, urlsplit


def build_credentials(
    username: str, password: str, url: str, namespace: str = "lkm",
    *, required: bool = False,
) -> dict[str, str]:
    if not password and not url and not required:
        return {"username": username, "password": "", "url": "", "config": ""}
    # These values also enter RabbitMQ's line-oriented configuration. Reject
    # ambiguous config characters before any Secret document reaches stdout.
    if not re.fullmatch(r"[A-Za-z0-9._~-]+", username):
        raise ValueError("RABBITMQ_DEFAULT_USER contains unsupported characters")
    if not re.fullmatch(r"[A-Za-z0-9._~!@$%+/:=-]+", password):
        raise ValueError(
            "RABBITMQ_DEFAULT_PASS must be nonempty and use letters, digits or "
            "._~!@$%+/:=- (no whitespace, quotes, backslashes or #)"
        )
    generated = (
        f"amqp://{quote(username, safe='')}:{quote(password, safe='')}"
        "@rabbitmq:5672/%2F"
    )
    if url:
        try:
            parsed = urlsplit(url)
            valid = (
                not any(ord(c) <= 32 for c in url)
                and parsed.scheme == "amqp" and parsed.port in (None, 5672)
                and parsed.hostname in {
                    "rabbitmq", f"rabbitmq.{namespace}",
                    f"rabbitmq.{namespace}.svc",
                    f"rabbitmq.{namespace}.svc.cluster.local",
                }
                and unquote(parsed.username or "") == username
                and unquote(parsed.password or "") == password
                and (unquote(parsed.path[1:]) or "/") == "/"
                and not parsed.fragment
            )
        except ValueError:
            valid = False
        if not valid:
            raise ValueError(
                "LKM_RABBITMQ_URL must match RABBITMQ_DEFAULT_USER/PASS, "
                "the in-cluster rabbitmq:5672 endpoint and the / vhost"
            )
    return {
        "username": username, "password": password, "url": url or generated,
        "config": f"default_user = {username}\ndefault_pass = {password}\n",
    }


def application_lines(values: dict[str, str]) -> str:
    return "\n".join(
        f"  {key}: {json.dumps(values[field], ensure_ascii=True)}"
        for key, field in (
            ("RABBITMQ_DEFAULT_USER", "username"),
            ("RABBITMQ_DEFAULT_PASS", "password"),
            ("LKM_RABBITMQ_URL", "url"),
        )
    )


def operator_secret(values: dict[str, str], namespace: str) -> dict | None:
    if not values["password"]:
        return None
    return {
        "apiVersion": "v1", "kind": "Secret", "type": "Opaque",
        "metadata": {
            "name": "rabbitmq-user", "namespace": namespace,
            "labels": {"app.kubernetes.io/part-of": "lkm"},
        },
        "stringData": {
            "username": values["username"], "password": values["password"],
            "default_user.conf": values["config"],
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("validate", "application", "operator"))
    args = parser.parse_args()
    namespace = os.environ.get("LKM_K8S_RABBITMQ_NAMESPACE", "lkm")
    try:
        values = build_credentials(
            os.environ.get("LKM_K8S_RABBITMQ_USER", "lkm"),
            os.environ.get("LKM_K8S_RABBITMQ_PASSWORD", ""),
            os.environ.get("LKM_K8S_RABBITMQ_URL", ""), namespace,
            required=os.environ.get("LKM_K8S_MESSAGE_BUS") == "rabbitmq",
        )
    except ValueError as exc:
        sys.exit(f"[gen-secret] {exc}")
    if args.mode == "application":
        print(application_lines(values))
    elif args.mode == "operator":
        secret = operator_secret(values, namespace)
        if secret is not None:
            print("---")
            print(json.dumps(secret))


if __name__ == "__main__":
    main()
