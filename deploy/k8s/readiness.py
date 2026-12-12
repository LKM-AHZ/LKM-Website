"""Describe desired workload revisions without importing a Kubernetes client."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

REVISION = "lkm.dev/dependency-spec"
CONFIGURATION = "lkm.dev/configuration"


@dataclass(frozen=True)
class Target:
    kind: str
    name: str
    revision: str
    replicas: int
    autoscaled: bool = False

    @property
    def ref(self) -> str:
        return f"{self.kind.lower()}/{self.name}"


def fingerprint(value: dict) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def referenced_configmaps(template: dict) -> set[str]:
    """Collect same-namespace ConfigMaps consumed by a Pod, including init work."""
    spec = template.get("spec", {})
    names = set()
    for container in (*spec.get("initContainers", []), *spec.get("containers", [])):
        for source in container.get("envFrom", []):
            if ref := source.get("configMapRef"):
                names.add(ref["name"])
        for env in container.get("env", []):
            if ref := env.get("valueFrom", {}).get("configMapKeyRef"):
                names.add(ref["name"])
    for volume in spec.get("volumes", []):
        if ref := volume.get("configMap"):
            names.add(ref["name"])
        for source in volume.get("projected", {}).get("sources", []):
            if ref := source.get("configMap"):
                names.add(ref["name"])
    return names


def prepare(
    resources: list[dict],
    *,
    configuration: list[dict] | None = None,
) -> list[Target]:
    """Stamp deterministic revisions into direct and Operator-owned Pod templates.

    The marker changes only with the authored configuration, not on every release.
    Operators must propagate it before old Ready replicas can satisfy the barrier.
    Direct workloads also include the rendered ConfigMaps that their Pods consume.
    """
    configmaps = {
        (r["metadata"].get("namespace", "lkm"), r["metadata"]["name"]): r
        for r in (resources if configuration is None else configuration)
        if r["kind"] == "ConfigMap"
    }
    autoscaled = {
        r["spec"]["scaleTargetRef"]["name"] for r in resources
        if r["kind"] in {"HorizontalPodAutoscaler", "ScaledObject"}
    }
    targets = []
    for resource in resources:
        kind, name, spec = resource["kind"], resource["metadata"]["name"], resource.get("spec", {})
        if kind in {"Deployment", "StatefulSet"}:
            template = spec["template"]
            annotations = template.setdefault("metadata", {}).setdefault("annotations", {})
            annotations.pop(REVISION, None)
            annotations.pop(CONFIGURATION, None)
            namespace = resource["metadata"].get("namespace", "lkm")
            consumed = {}
            for ref in sorted(referenced_configmaps(template)):
                source = configmaps.get((namespace, ref))
                if source is not None:
                    consumed[ref] = {
                        key: source.get(key, {}) for key in ("data", "binaryData")
                    }
            if consumed:
                annotations[CONFIGURATION] = fingerprint(consumed)
            revision = fingerprint(template)
            annotations[REVISION] = revision
            targets.append(Target(kind, name, revision, spec.get("replicas", 1), name in autoscaled))
        elif kind == "RedisFailover":
            common = {k: v for k, v in spec.items() if k not in {"redis", "sentinel"}}
            for role, workload, prefix in (
                ("redis", "StatefulSet", "rfr"), ("sentinel", "Deployment", "rfs"),
            ):
                settings = spec[role]
                annotations = settings.setdefault("podAnnotations", {})
                annotations.pop(REVISION, None)
                revision = fingerprint({"settings": settings, "common": common})
                annotations[REVISION] = revision
                targets.append(Target(workload, f"{prefix}-{name}", revision, settings["replicas"]))
        elif kind == "RabbitmqCluster":
            template = spec.setdefault("override", {}).setdefault("statefulSet", {}).setdefault(
                "spec", {}
            ).setdefault("template", {})
            annotations = template.setdefault("metadata", {}).setdefault("annotations", {})
            annotations.pop(REVISION, None)
            revision = fingerprint(spec)
            annotations[REVISION] = revision
            targets.append(Target("StatefulSet", f"{name}-server", revision, spec.get("replicas", 1)))
    return targets


def ready(resource: dict | None, target: Target) -> bool:
    if not resource or resource["metadata"].get("deletionTimestamp"):
        return False
    spec, status, meta = resource["spec"], resource.get("status", {}), resource["metadata"]
    if spec["template"].get("metadata", {}).get("annotations", {}).get(REVISION) != target.revision:
        return False
    generation = meta.get("generation", 0)
    if not generation or (status.get("observedGeneration") or 0) < generation:
        return False
    replicas = spec.get("replicas", 1)
    if target.autoscaled and target.replicas > 0:
        if replicas < 1:
            return False
    elif replicas != target.replicas:
        return False
    if target.kind == "Deployment":
        for condition in status.get("conditions", []):
            if (
                condition["type"] == "Progressing" and condition["status"] == "False"
                and condition.get("reason") == "ProgressDeadlineExceeded"
            ):
                raise RuntimeError(f"{target.ref} 超过滚动进度期限")
    if (status.get("replicas") or 0) != replicas:
        return False
    if (status.get("terminatingReplicas") or 0) > 0:
        return False
    if (status.get("readyReplicas") or 0) < replicas or (status.get("updatedReplicas") or 0) < replicas:
        return False
    if target.kind == "Deployment" and (status.get("availableReplicas") or 0) < replicas:
        return False
    return True


def certificate_ready(resource: dict | None) -> bool:
    if not resource or resource["metadata"].get("deletionTimestamp"):
        return False
    generation = resource["metadata"].get("generation", 0)
    return bool(generation) and any(
        c["type"] == "Ready" and c["status"] == "True"
        and c.get("observedGeneration", 0) >= generation
        for c in resource.get("status", {}).get("conditions", [])
    )
