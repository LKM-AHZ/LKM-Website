"""Hand replica ownership to HPA/KEDA without resetting a live Deployment."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass

LAST_APPLIED = "kubectl.kubernetes.io/last-applied-configuration"


@dataclass(frozen=True)
class Bounds:
    minimum: int
    maximum: int


def targets(resources: list[dict]) -> dict[str, Bounds]:
    """Validate this release's always-on Deployment autoscalers without I/O."""
    deployments = {
        r["metadata"]["name"]: r for r in resources
        if r["kind"] == "Deployment"
        and r["metadata"].get("namespace", "lkm") == "lkm"
    }
    result = {}
    for resource in resources:
        kind = resource["kind"]
        if kind not in {"HorizontalPodAutoscaler", "ScaledObject"}:
            continue
        meta, spec = resource["metadata"], resource["spec"]
        ref = spec["scaleTargetRef"]
        name = ref["name"]
        if (
            meta.get("namespace", "lkm") != "lkm"
            or ref.get("kind", "Deployment") != "Deployment"
            or ref.get("apiVersion", "apps/v1") != "apps/v1"
            or name not in deployments
        ):
            raise ValueError(f"{kind}/{meta['name']} 必须指向本次清单内的 lkm Deployment")
        if name in result:
            raise ValueError(f"Deployment/{name} 存在多个扩缩控制器")
        if kind == "HorizontalPodAutoscaler":
            minimum, maximum = spec.get("minReplicas", 1), spec.get("maxReplicas")
        else:
            minimum, maximum = spec.get("minReplicaCount", 0), spec.get("maxReplicaCount", 100)
        if (
            type(minimum) is not int or type(maximum) is not int
            or minimum < 1 or maximum < minimum
        ):
            raise ValueError(f"{kind}/{meta['name']} 的 HA 副本区间必须满足 1 <= min <= max")
        initial = deployments[name]["spec"].get("replicas", minimum)
        if type(initial) is not int or not minimum <= initial <= maximum:
            raise ValueError(f"Deployment/{name} 的初始副本须位于扩缩区间；停用时需同时移除扩缩器")
        result[name] = Bounds(minimum, maximum)
    return result


def handoff(
    resources: list[dict],
    bounds: dict[str, Bounds],
    *,
    read: Callable[[str, str], dict | None],
    write: Callable[..., object],
) -> None:
    """Remove only replica ownership from the old client-side apply baseline.

    Removing replicas directly from a manifest would reset it to the API default
    if its last-applied annotation still owns the field. Migrate that annotation
    first using an atomic UID/resourceVersion-guarded JSON patch. No scale write
    is made; HPA can change the live count while the new template is applied.
    """
    pending = []
    for resource in resources:
        name = resource["metadata"]["name"]
        if (
            resource["kind"] != "Deployment" or name not in bounds
            or resource["metadata"].get("namespace", "lkm") != "lkm"
        ):
            continue
        current = read("deployment", name)
        if current is None:
            resource["spec"].setdefault("replicas", bounds[name].minimum)
            continue
        meta = current["metadata"]
        count = current.get("spec", {}).get("replicas", 1)
        if meta.get("deletionTimestamp") or type(count) is not int or count < 1:
            raise RuntimeError(f"Deployment/{name} 正在删除或已停用，请先恢复后再发布")
        operations = None
        stored = meta.get("annotations", {}).get(LAST_APPLIED)
        if stored is not None:
            try:
                original = json.loads(stored)
                spec = original["spec"]
                if not isinstance(spec, dict):
                    raise ValueError("last-applied spec is not an object")
            except (TypeError, ValueError, KeyError) as exc:
                raise RuntimeError(f"Deployment/{name} 的 last-applied 记录无效，未更改") from exc
            if "replicas" in spec:
                if not meta.get("uid") or not meta.get("resourceVersion"):
                    raise RuntimeError(f"Deployment/{name} 缺少 UID/资源版本，无法交接副本管理")
                spec.pop("replicas")
                operations = [
                    {"op": "test", "path": "/metadata/uid", "value": meta["uid"]},
                    {"op": "test", "path": "/metadata/resourceVersion", "value": meta["resourceVersion"]},
                    {"op": "replace", "path": "/metadata/annotations/" + LAST_APPLIED.replace("/", "~1"),
                     "value": json.dumps(original, separators=(",", ":"))},
                ]
        pending.append((resource, operations))
    # Validate all snapshots before changing any annotation. A concurrent HPA
    # update can make a test fail; stop and let a later release reread the count.
    for resource, operations in pending:
        if operations:
            write(
                "patch", "deployment/" + resource["metadata"]["name"], "--type=json",
                "-p", json.dumps(operations), "--request-timeout=15s",
            )
        resource["spec"].pop("replicas", None)


def check_live(resources: list[dict], hpas: list[dict], scaled: list[dict]) -> None:
    """Do not create a second controller or overwrite a KEDA-owned HPA."""
    wanted = {
        r["spec"]["scaleTargetRef"]["name"]: r for r in resources
        if r["kind"] in {"HorizontalPodAutoscaler", "ScaledObject"}
    }
    live_scaled = {r["metadata"]["name"]: r for r in scaled}
    for current in scaled:
        target = current["spec"]["scaleTargetRef"]["name"]
        desired = wanted.get(target)
        if desired and (
            desired["kind"] != "ScaledObject"
            or desired["metadata"]["name"] != current["metadata"]["name"]
        ):
            raise RuntimeError(f"{target} 已有其他 KEDA 控制器，请先按维护流程交接")
    for current in hpas:
        target = current["spec"]["scaleTargetRef"]["name"]
        desired = wanted.get(target)
        if desired is None:
            continue
        meta = current["metadata"]
        owners = [r for r in meta.get("ownerReferences", []) if r.get("controller")]
        if desired["kind"] == "HorizontalPodAutoscaler":
            if meta["name"] != desired["metadata"]["name"] or owners:
                raise RuntimeError(f"{target} 已有其他 HPA 所有者，拒绝覆盖")
            continue
        desired_name = desired["metadata"]["name"]
        hpa_name = desired["spec"].get("advanced", {}).get(
            "horizontalPodAutoscalerConfig", {}
        ).get("name", "keda-hpa-" + desired_name)
        if meta["name"] != hpa_name:
            raise RuntimeError(f"{target} 已有不同名称的 HPA，拒绝启动双控制器")
        owner = live_scaled.get(desired_name, {}).get("metadata", {})
        if owners:
            if not owner.get("uid") or len(owners) != 1 or (
                owners[0].get("kind"), owners[0].get("name"), owners[0].get("uid")
            ) != ("ScaledObject", desired_name, owner.get("uid")):
                raise RuntimeError(f"{target} 的 HPA 所有者不匹配，拒绝接管")
        elif (
            desired["metadata"].get("annotations", {}).get(
                "scaledobject.keda.sh/transfer-hpa-ownership"
            ) != "true"
            or meta.get("labels", {}).get("app.kubernetes.io/part-of") != "lkm"
        ):
            raise RuntimeError(f"{target} 的旧 HPA 未声明允许交接或不属于 lkm")
