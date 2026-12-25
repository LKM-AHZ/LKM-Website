"""Require rate samples from every current HTTP Pod before release completion."""

from __future__ import annotations

import ipaddress
import json
import math
import re


def web_targets(apps: list[dict]) -> set[str]:
    return {
        r["spec"]["scaleTargetRef"]["name"] for r in apps
        if r["kind"] == "ScaledObject"
        and r["spec"]["scaleTargetRef"]["name"] in {"backend", "auth"}
        and any(t["type"] == "prometheus" for t in r["spec"].get("triggers", []))
    }


def coverage_query(name: str, deployment: dict | None, endpoints: dict | None) -> str | None:
    if name not in {"backend", "auth"} or not deployment or not endpoints:
        return None
    count = deployment.get("spec", {}).get("replicas", 0)
    if type(count) is not int or count < 1:
        return None
    addresses = set()
    for subset in endpoints.get("subsets", []):
        if not any(p.get("port") == 9100 for p in subset.get("ports", [])):
            continue
        for address in subset.get("addresses", []):
            ip = ipaddress.ip_address(address["ip"])
            addresses.add(f"[{ip}]:9100" if ip.version == 6 else f"{ip}:9100")
    if len(addresses) != count:
        return None
    pattern = "|".join(re.escape(value) for value in sorted(addresses))
    selectors = f'job="lkm-{name}",instance=~{json.dumps(pattern)}'
    return (
        f"(count(up{{{selectors}}} == 1) == {count}) and "
        f'(count(rate(lkm_http_requests_total{{{selectors},service="{name}"}}[2m])) == {count})'
    )


def covered(response: dict) -> bool:
    if not isinstance(response, dict) or response.get("status") != "success":
        return False
    data = response.get("data", {})
    if not isinstance(data, dict):
        return False
    result = data.get("result", [])
    if data.get("resultType") != "vector" or not isinstance(result, list) or len(result) != 1:
        return False
    try:
        value = float(result[0]["value"][1])
        return math.isfinite(value) and value > 0
    except (KeyError, IndexError, TypeError, ValueError):
        return False
