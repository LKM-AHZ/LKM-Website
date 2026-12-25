"""把 Sentinel 当前 master 同步到 `redis` Service 的 Endpoints。

APISIX 的 limit-count 只支持单地址 Redis，不认识 Sentinel；本控制器每 5 秒查询
Sentinel 并核对 ROLE 后 PATCH Endpoints。持续发现失败时撤下旧地址。
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import ssl
import time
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
_MAX_STALE = float(os.environ.get("MAX_STALE_S", "15"))
_READY = Path("/tmp/redis-master-controller.ready")
_HEARTBEAT = Path("/tmp/redis-master-controller.alive")


def parse_master_addr(value: object) -> tuple[str, int] | None:
    """把 Sentinel 的返回（tuple/str/list）归一为 (host, port)。"""
    try:
        if isinstance(value, bytes):
            value = value.decode()
        if isinstance(value, str):
            host, sep, port = value.rpartition(":")
            if not sep:
                return None
            host = host.removeprefix("[").removesuffix("]")
        elif isinstance(value, (tuple, list)) and len(value) == 2:
            host, port = value
        else:
            return None
        if isinstance(host, bytes):
            host = host.decode()
        if (
            not isinstance(host, str) or not host
            or not isinstance(port, (str, bytes, int)) or isinstance(port, bool)
        ):
            return None
        # Endpoints 的地址必须为 IP，不能把错误的 DNS 名或本机地址写入 Service。
        address = ipaddress.ip_address(host)
        number = int(port)
        if (
            address.is_loopback or address.is_link_local or address.is_unspecified
            or address.is_multicast or "%" in host or not 1 <= number <= 65535
        ):
            return None
        return str(address), number
    except (TypeError, ValueError, UnicodeError):
        return None


def build_endpoints(ip: str, port: int, name: str = _ENDPOINTS_NAME) -> dict:
    master = parse_master_addr((ip, port))
    if master is None:
        raise ValueError("Sentinel did not return a routable Redis Pod IP and port")
    ip, port = master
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
    if not hosts:
        raise ValueError("SENTINEL_HOSTS is empty")
    sentinel = redis.sentinel.Sentinel(
        hosts, socket_timeout=2, socket_connect_timeout=2, min_other_sentinels=1,
    )
    try:
        master = parse_master_addr(sentinel.discover_master(_MASTER_NAME))
        if master is None:
            raise RuntimeError("Sentinel returned an invalid master address")
        # Sentinel 的观测可能落后于切主，不能把已降级的 replica 发布为写端点。
        with redis.Redis(
            host=master[0], port=master[1], socket_timeout=2,
            socket_connect_timeout=2,
        ) as client:
            role = client.role()
            if not role or role[0] not in ("master", b"master"):
                raise RuntimeError("Sentinel target is no longer a Redis master")
        return master
    finally:
        for client in sentinel.sentinels:
            client.close()


def _request(
    method: str,
    path: str,
    body: dict | None = None,
    content_type: str = "application/merge-patch+json",
) -> dict:
    token = Path(_TOKEN).read_text(encoding="utf-8").strip()
    ctx = ssl.create_default_context(cafile=_CA)
    request = urllib.request.Request(
        f"https://kubernetes.default.svc{path}",
        data=json.dumps(body).encode() if body is not None else None,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": content_type,
        },
    )
    with urllib.request.urlopen(request, context=ctx, timeout=5) as response:
        return json.load(response)


def publish(subsets: list[dict]) -> None:
    """只写地址字段，带资源版本以免覆盖并发更新。对象由清单预建。"""
    path = f"/api/v1/namespaces/{_NAMESPACE}/endpoints/{_ENDPOINTS_NAME}"
    current = _request("GET", path)
    if current.get("subsets", []) == subsets:
        return
    _request("PATCH", path, {
        "metadata": {"resourceVersion": current["metadata"]["resourceVersion"]},
        "subsets": subsets,
    })


def sync_once() -> None:
    master = current_master()
    if master is None:
        raise RuntimeError("No Redis master discovered")
    ip, port = master
    body = build_endpoints(ip, port)
    publish(body["subsets"])


def touch(path: Path) -> None:
    pending = path.with_suffix(".pending")
    pending.write_text(str(time.monotonic()), encoding="utf-8")
    pending.replace(path)


def healthy(path: Path, max_age: float) -> bool:
    try:
        age = time.monotonic() - float(path.read_text(encoding="utf-8"))
        return 0 <= age <= max_age
    except (OSError, ValueError):
        return False


class Controller:
    def __init__(self) -> None:
        self.last_success: float | None = None

    def step(self) -> None:
        try:
            sync_once()
        except Exception as exc:
            _READY.unlink(missing_ok=True)
            print(f"redis-master-controller: discovery failed ({type(exc).__name__})",
                  flush=True)
            if (
                self.last_success is None
                or time.monotonic() - self.last_success >= _MAX_STALE
            ):
                try:
                    publish([])
                except Exception as cleanup:
                    print(
                        "redis-master-controller: cannot withdraw stale endpoint "
                        f"({type(cleanup).__name__})", flush=True,
                    )
        else:
            self.last_success = time.monotonic()
            touch(_READY)
        # 存活只表示循环仍在推进，不依赖 Sentinel/API 的健康。
        touch(_HEARTBEAT)


def main() -> None:
    if _INTERVAL <= 0 or _MAX_STALE < 0:
        raise ValueError("SYNC_INTERVAL_S must be positive and MAX_STALE_S nonnegative")
    _READY.unlink(missing_ok=True)
    controller = Controller()
    while True:
        controller.step()
        time.sleep(_INTERVAL)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--healthcheck", type=float)
    parser.add_argument("--liveness", type=float)
    args = parser.parse_args()
    if args.healthcheck is not None:
        raise SystemExit(0 if healthy(_READY, args.healthcheck) else 1)
    if args.liveness is not None:
        raise SystemExit(0 if healthy(_HEARTBEAT, args.liveness) else 1)
    main()
