"""一次渲染，依次发布依赖、认证库迁移、业务库迁移和应用。默认仅预览。"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import uuid
from functools import cache
from pathlib import Path

import yaml

OVERLAYS = Path(__file__).resolve().parent / "overlays"
KUBECTL = os.environ.get("KUBECTL", "kubectl")
MIGRATIONS = ("migrate-auth", "migrate-biz")
LOCK = "lkm-release-lock"


@cache
def context() -> str:
    # 发布期间即使切换了当前上下文，所有操作（含释放锁）仍指向同一个集群。
    return os.environ.get("LKM_KUBE_CONTEXT") or subprocess.check_output(
        [KUBECTL, "config", "current-context"], text=True
    ).strip()


def kubectl(*args: str, data: dict | None = None) -> str:
    cmd = [KUBECTL, "--context", context(), "-n", "lkm", *args]
    result = subprocess.run(
        cmd,
        check=True,
        text=True,
        input=json.dumps(data) if data else None,
        stdout=subprocess.PIPE if args[0] == "get" else None,
    )
    return result.stdout or ""


def split(docs: list[dict]) -> tuple[list[dict], dict[str, dict], list[dict]]:
    infra, jobs, apps = [], {}, []
    for resource in docs:
        kind, meta = resource["kind"], resource["metadata"]
        name = meta["name"]
        component = meta.get("labels", {}).get("app.kubernetes.io/component")
        if kind == "Job" and name in MIGRATIONS:
            if name in jobs:
                raise ValueError(f"重复的迁移 Job {name}")
            jobs[name] = resource
        elif (
            component in {"app", "worker"}
            or (kind == "Deployment" and component != "infra")
            or kind in {"HorizontalPodAutoscaler", "ScaledObject"}
        ):
            apps.append(resource)
        else:
            infra.append(resource)
    if set(jobs) != set(MIGRATIONS):
        raise ValueError("清单必须包含 migrate-auth 和 migrate-biz")
    return infra, jobs, apps


def image(workload: dict) -> str:
    return workload["spec"]["template"]["spec"]["containers"][0]["image"]


def prepare_apps(apps: list[dict], jobs: dict[str, dict], *, local: bool) -> None:
    # kind 重复导入同名镜像时也要触发滚动。只改内存中的模板，迁移完成后才提交。
    revision = uuid.uuid4().hex if local else None
    for app in apps:
        if app["kind"] != "Deployment":
            continue
        meta = app["metadata"]
        name = meta["name"]
        component = meta.get("labels", {}).get("app.kubernetes.io/component")
        if name == "auth":
            job = jobs["migrate-auth"]
        elif name in {"backend", "prefect-worker"} or component == "worker":
            job = jobs["migrate-biz"]
        else:
            continue
        if image(app) != image(job):
            raise ValueError(f"{name} 与迁移 Job 镜像不一致")
        if revision:
            template = app["spec"]["template"]["metadata"]
            template.setdefault("annotations", {})["lkm.dev/kind-release"] = revision


def job_state(job: dict) -> str:
    for condition in job.get("status", {}).get("conditions", []):
        if condition["status"] == "True" and condition["type"] in {"Complete", "Failed"}:
            return condition["type"]
    return "Pending"


def wait_job(name: str) -> None:
    print(f"等待 Job {name}", flush=True)
    deadline = time.monotonic() + 600
    while time.monotonic() < deadline:
        raw = kubectl("get", f"job/{name}", "-o", "json", "--request-timeout=15s")
        state = job_state(json.loads(raw))
        if state == "Complete":
            return
        if state == "Failed":
            raise RuntimeError(f"{name} 失败，请检查 kubectl -n lkm logs job/{name}")
        time.sleep(3)
    raise RuntimeError(f"{name} 等待超时，已停止发布")


def previous_jobs() -> set[str]:
    # 检查两条链后再做变更，避免上次超时退出时仍有迁移在跑。
    finished = set()
    for name in MIGRATIONS:
        raw = kubectl("get", f"job/{name}", "--ignore-not-found", "-o", "json")
        if not raw:
            continue
        job = json.loads(raw)
        labels = job["metadata"].get("labels", {})
        if labels.get("app.kubernetes.io/part-of") != "lkm" or job_state(job) == "Pending":
            raise RuntimeError(f"{name} 尚未结束或不属于 lkm，拒绝替换")
        finished.add(name)
    return finished


def apply(resources: list[dict]) -> None:
    payload = {"apiVersion": "v1", "kind": "List", "items": resources}
    kubectl("apply", "-f", "-", data=payload)


def deploy(docs: list[dict], *, overlay: str, preview: bool = False) -> None:
    infra, jobs, apps = split(docs)
    prepare_apps(apps, jobs, local=overlay == "kind" and not preview)
    print(f"{overlay} 依赖 {len(infra)} 项 → migrate-auth → migrate-biz → 应用 {len(apps)} 项")
    for name in MIGRATIONS:
        ref = image(jobs[name])
        print(f"{name} 使用 {ref}", flush=True)
        tag = ref.rsplit("/", 1)[-1].partition(":")[2]
        if not preview and overlay != "kind" and tag in {"", "latest"}:
            raise ValueError(
                f"{ref} 未固定版本，请在生产 overlay 中将 latest 替换为发布标签或摘要"
            )
    if preview:
        return

    # create 原子互斥。获取失败时不可执行 finally，以免释放另一个发布的锁。
    kubectl("create", "configmap", LOCK, "--from-literal=owner=release.py")
    try:
        finished = previous_jobs()
        apply(infra)
        kubectl("rollout", "status", "statefulset/postgres", "--timeout=10m")
        wait_job("minio-init")
        for name in MIGRATIONS:
            if name in finished:
                kubectl(
                    "delete", f"job/{name}", "--ignore-not-found", "--wait", "--timeout=2m"
                )
            kubectl("create", "-f", "-", data=jobs[name])
            wait_job(name)
        apply(apps)
        for item in docs:
            if item["kind"] == "Deployment":
                target = "deployment/" + item["metadata"]["name"]
                kubectl("rollout", "status", target, "--timeout=10m")
    finally:
        kubectl("delete", "configmap", LOCK)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("overlay", choices=("kind", "prod", "rabbitmq"))
    parser.add_argument("--apply", action="store_true", help="发布到当前 kubectl 上下文")
    args = parser.parse_args()
    raw = subprocess.check_output([
        KUBECTL, "kustomize", str(OVERLAYS / args.overlay),
        "--load-restrictor", "LoadRestrictionsNone",
    ])
    docs = list(yaml.safe_load_all(raw))
    deploy(docs, overlay=args.overlay, preview=not args.apply)


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, ValueError, subprocess.CalledProcessError, yaml.YAMLError) as exc:
        sys.exit(str(exc))
