"""把 Sentinel 当前 master 同步到 `redis` Service 的 Endpoints。

APISIX 的 limit-count 只支持单地址 Redis，不认识 Sentinel；本控制器每 5 秒查询
Sentinel 并 PATCH Endpoints，让 `redis:6379` 始终指向当前 master。
"""

from __future__ import annotations

import json
import os
import ssl
import time
import urllib.error
import urllib.request
from pathlib import Path

import redis.sentinel

_CA = "/var/run/secrets/kubernetes.io/serviceaccount/ca.crt"
_TOKEN = "/var/run/secrets/kubernetes.io/serviceaccount/token"
_NAMESPACE = os.environ.get("NAMESPACE", "lkm")
_ENDPOINTS_NAME = os.environ.get("ENDPOINTS_NAME", "redis")
_MASTER_NAME = os.environ.get("MASTER_NAME", "mymaster")
_SENTINEL_HOSTS = os.environ.get("SENTINEL_HOSTS", "rfs-redis-core:26379")
_INTERVAL = float(os.environ.get("SYNC_INTERVAL_S", "5"))


def parse_master_addr(value: object) -> tuple[str, int] | None:
    """把 Sentinel 的返回（tuple/str/list）归一为 (host, port)。"""
    if value is None:
        return None
    if isinstance(value, (tuple, list)) and len(value) >= 2:
        host, port = value[0], value[1]
    elif isinstance(value, bytes):
        host, _, port = value.decode().partition(":")
    elif isinstance(value, str):
        host, _, port = value.partition(":")
    else:
        return None
    if isinstance(host, bytes):
        host = host.decode()
    if isinstance(port, bytes):
        port = port.decode()
    try:
        return str(host), int(port)
    except (TypeError, ValueError):
        return None


def build_endpoints(ip: str, port: int, name: str = _ENDPOINTS_NAME) -> dict:
    return {
        "apiVersion": "v1",
        "kind": "Endpoints",
        "metadata": {"name": name, "namespace": _NAMESPACE},
        "subsets": [
            {
                "addresses": [{"ip": ip}],
                "ports": [{"port": port, "protocol": "TCP", "name": "redis"}],
            }
        ],
    }


def current_master() -> tuple[str, int] | None:
    hosts = []
    for item in _SENTINEL_HOSTS.split(","):
        host, _, port = item.strip().partition(":")
        if host:
            hosts.append((host, int(port or 26379)))
    sentinel = redis.sentinel.Sentinel(hosts, socket_timeout=2)
    return parse_master_addr(sentinel.discover_master(_MASTER_NAME))


def _request(
    method: str,
    path: str,
    body: dict,
    content_type: str = "application/merge-patch+json",
) -> None:
    token = Path(_TOKEN).read_text(encoding="utf-8").strip()
    ctx = ssl.create_default_context(cafile=_CA)
    request = urllib.request.Request(
        f"https://kubernetes.default.svc{path}",
        data=json.dumps(body).encode(),
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": content_type,
        },
    )
    with urllib.request.urlopen(request, context=ctx, timeout=5):
        return None


def sync_once() -> None:
    master = current_master()
    if master is None:
        return
    ip, port = master
    body = build_endpoints(ip, port)
    path = f"/api/v1/namespaces/{_NAMESPACE}/endpoints/{_ENDPOINTS_NAME}"
    try:
        _request("PATCH", path, body)
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise
        _request(
            "POST",
            f"/api/v1/namespaces/{_NAMESPACE}/endpoints",
            body,
            content_type="application/json",
        )


def main() -> None:
    while True:
        try:
            sync_once()
        except Exception as exc:
            print(f"redis-master-controller: {exc}", flush=True)
        time.sleep(_INTERVAL)


if __name__ == "__main__":
    main()
