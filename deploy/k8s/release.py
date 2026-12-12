"""一次渲染，依次发布依赖、认证库迁移、业务库迁移和应用。默认仅预览。"""

from __future__ import annotations

import argparse
import base64
import binascii
import copy
import json
import os
import signal
import subprocess
import sys
import time
import uuid
from functools import cache
from pathlib import Path
from urllib.parse import quote, urlsplit

import yaml

if __package__:
    from . import autoscaling
    from . import release_bundle
    from . import rps_readiness
    from .rabbitmq_credentials import build_credentials
    from . import readiness
    from . import release_control as control
else:
    import autoscaling
    import release_bundle
    import rps_readiness
    from rabbitmq_credentials import build_credentials
    import readiness
    import release_control as control

OVERLAYS = Path(__file__).resolve().parent / "overlays"
KUBECTL = os.environ.get("KUBECTL", "kubectl")
MIGRATIONS = ("migrate-auth", "migrate-biz", "migrate-bot")
INIT_JOBS = ("minio-init",)
LOCK = control.LOCK


class ReleaseInterrupted(KeyboardInterrupt):
    """Terminate the local publisher while preserving remote migration Jobs."""


def terminate(_signum: int, _frame: object) -> None:
    raise ReleaseInterrupted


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
        stdout=subprocess.PIPE if (
            args[0] == "get" or "--raw" in args or ("-o" in args and "json" in args)
        ) else None,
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
    required = {"migrate-auth", "migrate-biz"}
    if any(item["kind"] == "Deployment" and item["metadata"]["name"] == "lkmbot" and item.get("spec", {}).get("replicas", 1) > 0 for item in apps):
        required.add("migrate-bot")
    if not required.issubset(jobs):
        raise ValueError("清单缺少迁移 Job: " + ", ".join(sorted(required-set(jobs))))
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
        elif name == "lkmbot" and "migrate-bot" in jobs:
            job = jobs["migrate-bot"]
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


def wait_job(name: str, *, uid: str) -> None:
    print(f"等待 Job {name}", flush=True)
    deadline = time.monotonic() + 600
    while time.monotonic() < deadline:
        control.check()
        raw = kubectl("get", f"job/{name}", "-o", "json", "--request-timeout=15s")
        job = json.loads(raw)
        if job["metadata"].get("uid") != uid:
            raise RuntimeError(f"{name} 已被替换，拒绝接受其他 Job 的结果")
        if job["metadata"].get("deletionTimestamp"):
            raise RuntimeError(f"{name} 正在被删除，已停止发布")
        session = control.CURRENT.get()
        if session and job["metadata"].get("annotations", {}).get(control.OWNER) != session.owner:
            raise RuntimeError(f"{name} 的发布所有权发生变化，已停止发布")
        state = job_state(job)
        if state == "Complete":
            return
        if state == "Failed":
            raise RuntimeError(f"{name} 失败，请检查 kubectl -n lkm logs job/{name}")
        time.sleep(3)
    raise RuntimeError(f"{name} 等待超时，已停止发布")


def previous_jobs() -> dict[str, str]:
    # 检查两条链后再做变更，避免上次超时退出时仍有迁移在跑。
    finished = {}
    for name in (*INIT_JOBS, *MIGRATIONS):
        raw = kubectl("get", f"job/{name}", "--ignore-not-found", "-o", "json")
        if not raw:
            continue
        job = json.loads(raw)
        labels = job["metadata"].get("labels", {})
        if (
            labels.get("app.kubernetes.io/part-of") != "lkm" or job_state(job) == "Pending"
            or job["metadata"].get("deletionTimestamp") or not job["metadata"].get("uid")
        ):
            raise RuntimeError(f"{name} 尚未结束或不属于 lkm，拒绝替换")
        finished[name] = job["metadata"]["uid"]
    return finished


def apply(resources: list[dict]) -> None:
    payload = {"apiVersion": "v1", "kind": "List", "items": resources}
    control.require().write("apply", "-f", "-", data=payload)


def delete_finished_job(name: str, uid: str) -> None:
    control.require().check()
    current = read_resource("job", name)
    if current is None:
        return  # The previous completed Job may have expired through its TTL.
    meta = current["metadata"]
    if (
        meta.get("uid") != uid
        or meta.get("labels", {}).get("app.kubernetes.io/part-of") != "lkm"
        or job_state(current) == "Pending"
    ):
        raise RuntimeError(f"{name} 在发布准备后发生变化，拒绝删除")
    try:
        control.delete_uid(control.require().write, "jobs", name, uid)
    except subprocess.CalledProcessError as original:
        try:
            gone = read_resource("job", name) is None
        except subprocess.CalledProcessError:
            raise original
        if gone:
            return
        raise
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        control.check()
        current = read_resource("job", name)
        if current is None:
            return
        if current["metadata"].get("uid") != uid:
            raise RuntimeError(f"{name} 删除期间被其他 Job 替换，已停止发布")
        time.sleep(2)
    raise RuntimeError(f"{name} 的旧 Job/Pod 尚未清理完毕，已停止发布")


def run_job(job: dict, previous_uid: str | None) -> None:
    session = control.require()
    name = job["metadata"]["name"]
    if previous_uid:
        delete_finished_job(name, previous_uid)
    desired = copy.deepcopy(job)
    desired["metadata"].setdefault("annotations", {})[control.OWNER] = session.owner
    desired["spec"]["template"].setdefault("metadata", {}).setdefault("annotations", {})[
        control.OWNER
    ] = session.owner
    raw = session.write("create", "-f", "-", "-o", "json", data=desired)
    uid = json.loads(raw).get("metadata", {}).get("uid")
    if not uid:
        raise RuntimeError(f"{name} 创建结果缺少 UID，保留现场并停止发布")
    wait_job(name, uid=uid)


def ensure_redis_storage(infra: list[dict]) -> None:
    """Operator 无法给现有 emptyDir StatefulSet 原地增加卷声明模板。"""
    for item in infra:
        if item["kind"] != "RedisFailover":
            continue
        claim = item["spec"]["redis"].get("storage", {}).get("persistentVolumeClaim")
        if not claim:
            continue
        name = "rfr-" + item["metadata"]["name"]
        raw = kubectl("get", f"statefulset/{name}", "--ignore-not-found", "-o", "json")
        if not raw:
            continue
        current = json.loads(raw)
        templates = current.get("spec", {}).get("volumeClaimTemplates", [])
        existing = next((c for c in templates
                         if c["metadata"]["name"] == claim["metadata"]["name"]), None)
        if existing is None:
            raise RuntimeError(
                f"{name} 的现有卷模板与目标 PVC 不一致，无法原地添加或重命名。"
                "请先按 deploy/k8s/README.md 迁移 Redis 数据，再重新发布"
            )
        # StorageClass 与访问模式同样不能通过更新 CR 原地替换。
        for key in ("storageClassName", "accessModes"):
            if claim["spec"].get(key) != existing["spec"].get(key):
                raise RuntimeError(
                    f"{name} 的 PVC {key} 与目标不一致，请先迁移存储再重新发布"
                )
        desired_size = claim["spec"]["resources"]["requests"]["storage"]
        current_size = existing["spec"]["resources"]["requests"]["storage"]
        if current_size != desired_size:
            raise RuntimeError(
                f"{name} 的卷容量模板发生变化，请单独规划 PVC 扩容和模板更新再发布"
            )


def read_resource(kind: str, name: str) -> dict | None:
    raw = kubectl(
        "get", f"{kind}/{name}", "--ignore-not-found", "-o", "json", "--request-timeout=15s"
    )
    return json.loads(raw) if raw else None


def read_secret(name: str) -> dict[str, str]:
    resource = read_resource("secret", name)
    if resource is None:
        raise RuntimeError(f"缺少 Secret {name}，请先生成并提交凭据")
    try:
        return {
            key: base64.b64decode(value, validate=True).decode("utf-8")
            for key, value in resource.get("data", {}).items()
            if key in {
                "username", "password", "default_user.conf",
                "RABBITMQ_DEFAULT_USER", "RABBITMQ_DEFAULT_PASS", "LKM_RABBITMQ_URL",
                "LKM_LIVEKIT_API_KEY", "LKM_LIVEKIT_API_SECRET", "LIVEKIT_KEYS",
                "LKM_BOT_DATABASE_URL", "LKM_BOT_DASHBOARD_JWT_SECRET",
                "LKM_CENTRIFUGO_TOKEN_SECRET", "LKM_CENTRIFUGO_SUBSCRIPTION_SECRET",
                "LKM_CENTRIFUGO_API_KEY",
                "LKM_APNS_KEY_ID", "LKM_APNS_TEAM_ID", "LKM_APNS_BUNDLE_ID",
            }
        }
    except (binascii.Error, UnicodeError, ValueError, TypeError):
        raise RuntimeError(f"Secret {name} 的 RabbitMQ 凭据编码无效") from None


def ensure_rabbitmq(infra: list[dict]) -> None:
    """在变更工作负载前确保 broker、应用和 KEDA 使用同源凭据。"""
    for item in infra:
        if item["kind"] != "RabbitmqCluster":
            continue
        name, spec = item["metadata"]["name"], item["spec"]
        secret_name = spec.get("secretBackend", {}).get("externalSecret", {}).get("name")
        if not secret_name:
            raise RuntimeError(f"{name} 必须配置 externalSecret")
        app = read_secret("lkm-secrets")
        try:
            values = build_credentials(
                app.get("RABBITMQ_DEFAULT_USER", ""),
                app.get("RABBITMQ_DEFAULT_PASS", ""),
                app.get("LKM_RABBITMQ_URL", ""), required=True,
            )
            if not app.get("LKM_RABBITMQ_URL"):
                raise ValueError("应用 Secret 中缺少 LKM_RABBITMQ_URL")
        except ValueError as exc:
            raise RuntimeError(str(exc)) from None
        broker = read_secret(secret_name)
        expected = {
            "username": values["username"], "password": values["password"],
            "default_user.conf": values["config"],
        }
        if any(broker.get(k) != v for k, v in expected.items()):
            raise RuntimeError(f"{secret_name} 与 lkm-secrets 的 RabbitMQ 凭据不一致")
        current = read_resource("rabbitmqcluster", name)
        backend = current.get("spec", {}).get("secretBackend", {}) if current else {}
        if current and (
            backend.get("externalSecret", {}).get("name") != secret_name
            or backend.get("vault")
        ):
            raise RuntimeError(
                f"{name} 已存在且使用其他凭据来源，请先迁移 broker 用户后再发布"
            )
        statefulset = read_resource("statefulset", f"{name}-server")
        if statefulset:
            claims = statefulset.get("spec", {}).get("volumeClaimTemplates", [])
            claim = next((c for c in claims if c["metadata"]["name"] == "persistence"), None)
            if claim is None or claim["spec"].get("storageClassName") != spec[
                "persistence"
            ].get("storageClassName"):
                raise RuntimeError(f"{name} 的现有存储类不匹配，请先迁移 RabbitMQ 数据")


def ensure_stateful_transitions(infra: list[dict]) -> None:
    for desired in infra:
        name = desired["metadata"]["name"]
        if desired["kind"] != "StatefulSet" or name not in {"postgres", "minio"}:
            continue
        live = read_resource("statefulset", name)
        if not live:
            continue
        if live["spec"]["serviceName"] != desired["spec"]["serviceName"]:
            raise RuntimeError(f"{name} 的节点发现服务发生变化，请先迁移 StatefulSet")
        if name == "postgres":
            containers = live["spec"]["template"]["spec"]["containers"]
            main = next(c for c in containers if c["name"] == "postgres")
            if main.get("command") != ["python3", "/etc/patroni/start.py"]:
                raise RuntimeError("现有 PostgreSQL 尚未使用显式 Patroni 入口，请先规划接管或恢复")
        templates = {c["metadata"]["name"]: c for c in live["spec"].get("volumeClaimTemplates", [])}
        for claim in desired["spec"]["volumeClaimTemplates"]:
            previous = templates.get(claim["metadata"]["name"])
            if previous is None:
                raise RuntimeError(f"{name} 的卷模板发生变化，请先迁移数据卷")
            storage = claim["spec"].get("storageClassName")
            if storage and previous["spec"].get("storageClassName") != storage:
                raise RuntimeError(f"{name} 的存储类发生变化，请先迁移数据卷")
    for desired in infra:
        if desired["kind"] == "Service" and desired["metadata"]["name"] == "minio":
            live = read_resource("service", "minio")
            if live and live["spec"].get("clusterIP") == "None":
                raise RuntimeError("旧 minio 为 headless Service，请先规划节点 DNS 和客户端服务迁移")


def ensure_livekit(infra: list[dict]) -> None:
    enabled = any(
        r["kind"] == "Deployment" and r["metadata"]["name"] == "livekit"
        and r["spec"].get("replicas", 1) > 0 for r in infra
    )
    if not enabled:
        return
    secret = read_secret("lkm-secrets")
    key, value = secret.get("LKM_LIVEKIT_API_KEY", ""), secret.get("LKM_LIVEKIT_API_SECRET", "")
    if not key or len(value) < 32 or any(c.isspace() or c == ":" for c in key):
        raise RuntimeError("LiveKit 已启用，需要有效 API key 和至少 32 字符的 API secret")
    if secret.get("LIVEKIT_KEYS") != f"{key}: {value}":
        raise RuntimeError("LIVEKIT_KEYS 与 backend 的 LiveKit API 凭据不一致")


def ensure_bot(apps: list[dict]) -> None:
    if not any(item["kind"] == "Deployment" and item["metadata"]["name"] == "lkmbot" and item["spec"].get("replicas", 1) > 0 for item in apps):
        return
    current = read_resource("deployment", "lkmbot")
    if current and current.get("spec", {}).get("replicas", 1) > 0:
        containers = current.get("spec", {}).get("template", {}).get("spec", {}).get("containers", [])
        environment = {item["name"]: item.get("value") for container in containers for item in container.get("env", [])}
        if environment.get("LKM_BOT_HA", "").lower() not in {"1", "true"}:
            raise RuntimeError("现有 Bot 仍在运行 SQLite 单写者；请先停止旧实例并按 docs/BOT_HA.md 完成数据搬迁")
    secret = read_secret("lkm-secrets")
    parsed = urlsplit(secret.get("LKM_BOT_DATABASE_URL", ""))
    if parsed.scheme not in {"postgresql", "postgresql+psycopg"} or not parsed.hostname or not parsed.username or not parsed.path.strip("/"):
        raise RuntimeError("Bot HA requires a PostgreSQL LKM_BOT_DATABASE_URL Secret")
    if len(secret.get("LKM_BOT_DASHBOARD_JWT_SECRET", "")) < 32:
        raise RuntimeError("Bot HA requires a shared dashboard JWT secret of at least 32 characters")


def ensure_blog_storage(apps: list[dict]) -> None:
    """The repository-name rename requires stopping old business processes first."""
    marker = "lkm.dev/blog-storage"
    for desired in apps:
        if desired["kind"] != "Deployment":
            continue
        annotations = desired["spec"]["template"]["metadata"].get("annotations", {})
        if annotations.get(marker) != "postgres-v1":
            continue
        name = desired["metadata"]["name"]
        current = read_resource("deployment", name)
        if not current:
            continue
        current_marker = current.get("spec", {}).get("template", {}).get(
            "metadata", {}
        ).get("annotations", {}).get(marker)
        if current_marker == "postgres-v1":
            continue
        if (current.get("spec", {}).get("replicas", 1)
                or current.get("status", {}).get("replicas", 0)):
            raise RuntimeError(
                f"Stop legacy business deployment {name} before blog PG migration; "
                "follow docs/BLOG_POSTGRES.md and pause its autoscaler first"
            )


def ensure_chat(docs: list[dict]) -> None:
    config = next((r.get("data", {}) for r in docs if r["kind"] == "ConfigMap" and r["metadata"]["name"] == "lkm-config"), {})
    if config.get("LKM_CHAT_TRANSPORT") != "centrifugo":
        return
    realtime = next((r for r in docs if r["kind"] == "Deployment" and r["metadata"]["name"] == "centrifugo"), None)
    if realtime is None or realtime["spec"].get("replicas", 1) < 2:
        raise RuntimeError("PG chat requires at least two Centrifugo replicas")
    secret = read_secret("lkm-secrets")
    for key in ("LKM_CENTRIFUGO_TOKEN_SECRET", "LKM_CENTRIFUGO_SUBSCRIPTION_SECRET", "LKM_CENTRIFUGO_API_KEY"):
        if len(secret.get(key, "")) < 32:
            raise RuntimeError(f"Chat requires {key} with at least 32 characters")
    gateway = next((r.get("data", {}) for r in docs if r["kind"] == "ConfigMap" and r["metadata"]["name"] == "lkm-gateway-config"), {})
    tinode = next((r for r in docs if r["kind"] == "StatefulSet" and r["metadata"]["name"] == "tinode"), None)
    if tinode is None or tinode["spec"].get("replicas", 1) != 0:
        raise RuntimeError("PG chat requires Tinode replicas=0; dual writers are forbidden")
    if gateway.get("LKM_CHAT_GATEWAY_PHASE") not in {"frozen", "cutover"}:
        raise RuntimeError("PG chat requires a frozen or cutover legacy gateway")
    if config.get("LKM_CHAT_WRITES_ENABLED", "false").lower() != "true":
        return
    if gateway.get("LKM_CHAT_GATEWAY_PHASE") != "cutover":
        raise RuntimeError("PG writes require the old-client 426 gate")
    for key in ("LKM_APNS_KEY_ID", "LKM_APNS_TEAM_ID", "LKM_APNS_BUNDLE_ID"):
        if not secret.get(key):
            raise RuntimeError(f"Chat cutover requires {key}")
    credentials = read_resource("secret", "lkm-chat-push")
    if not credentials or not all(credentials.get("data", {}).get(key) for key in ("fcm.json", "apns.p8")):
        raise RuntimeError("Chat cutover requires the FCM/APNs file Secret")
    current = read_resource("statefulset", "tinode")
    if current and (current.get("spec", {}).get("replicas", 1) or current.get("status", {}).get("replicas", 0)):
        raise RuntimeError("Stop Tinode before final import and cutover")
    record = read_resource("configmap", "lkm-chat-cutover-record")
    data = record.get("data", {}) if record else {}
    checksum = data.get("import_report_sha256", "")
    if len(checksum) != 64 or any(c not in "0123456789abcdef" for c in checksum):
        raise RuntimeError("Chat cutover requires an import report checksum")
    for key in ("client_release", "rehearsal_reference", "source_snapshot", "completed_at"):
        if not data.get(key, "").strip():
            raise RuntimeError(f"Chat cutover record is missing {key}")


def ensure_shared_volume(docs: list[dict]) -> None:
    for desired in docs:
        if desired["kind"] != "PersistentVolumeClaim" or desired["metadata"]["name"] not in {"lkm-backend-data", "lkmbot-shared-data"}:
            continue
        name = desired["metadata"]["name"]
        current = read_resource("pvc", name)
        if not current:
            continue
        target, live = desired["spec"], current["spec"]
        for field in ("accessModes", "storageClassName"):
            if field in target and target[field] != live.get(field):
                raise RuntimeError(f"{name} 共享卷模式或存储类发生变化，请先迁移数据")


def release_report() -> dict:
    lock = read_resource("configmap", LOCK)
    current = None
    if lock:
        current = {
            "uid": lock["metadata"].get("uid"),
            "resourceVersion": lock["metadata"].get("resourceVersion"),
            "deleting": bool(lock["metadata"].get("deletionTimestamp")),
            **{key: lock.get("data", {}).get(key) for key in (
                "owner", "overlay", "phase", "pid", "hostname", "startedAt",
            )},
        }
    jobs = []
    for name in (*INIT_JOBS, *MIGRATIONS):
        job = read_resource("job", name)
        if job is None:
            jobs.append({"name": name, "state": "Absent"})
            continue
        meta, status = job["metadata"], job.get("status", {})
        jobs.append({
            "name": name, "uid": meta.get("uid"), "state": job_state(job),
            "owner": meta.get("annotations", {}).get(control.OWNER),
            "deleting": bool(meta.get("deletionTimestamp")),
            "startedAt": status.get("startTime"), "completedAt": status.get("completionTime"),
            "active": status.get("active", 0), "failed": status.get("failed", 0),
        })
    return {"context": context(), "namespace": control.NAMESPACE, "lock": current, "jobs": jobs}


def wait_workloads(targets: list[readiness.Target], *, timeout: int = 600) -> None:
    pending = {target.ref: target for target in targets}
    deadline = time.monotonic() + timeout
    while pending and time.monotonic() < deadline:
        control.check()
        for ref, target in list(pending.items()):
            resource = read_resource(target.kind.lower(), target.name)
            if readiness.ready(resource, target):
                print(f"就绪 {ref}", flush=True)
                del pending[ref]
        if pending:
            time.sleep(3)
    if pending:
        raise RuntimeError("等待本次配置就绪超时: " + ", ".join(pending))


def wait_certificates(infra: list[dict]) -> None:
    pending = {r["metadata"]["name"] for r in infra if r["kind"] == "Certificate"}
    deadline = time.monotonic() + 900
    while pending and time.monotonic() < deadline:
        control.check()
        for name in list(pending):
            if readiness.certificate_ready(read_resource("certificate", name)):
                print(f"证书就绪 {name}", flush=True)
                pending.remove(name)
        if pending:
            time.sleep(3)
    if pending:
        raise RuntimeError("等待证书签发超时: " + ", ".join(sorted(pending)))


def wait_dependencies(infra: list[dict], targets: list[readiness.Target]) -> None:
    wait_certificates(infra)
    critical = {"postgres", "minio", "redis", "pulsar", "clamav", "livekit", "redis-master-controller"}
    for resource in infra:
        name = resource["metadata"]["name"]
        if resource["kind"] == "RedisFailover":
            critical.update((f"rfr-{name}", f"rfs-{name}"))
        elif resource["kind"] == "RabbitmqCluster":
            critical.add(f"{name}-server")
    wait_workloads([t for t in targets if t.name in critical], timeout=1800)


def ensure_autoscalers(apps: list[dict]) -> None:
    hpas = json.loads(kubectl("get", "hpa", "-o", "json", "--request-timeout=15s"))["items"]
    scaled = []
    if any(r["kind"] == "ScaledObject" for r in apps):
        scaled = json.loads(kubectl(
            "get", "scaledobjects.keda.sh", "-o", "json", "--request-timeout=15s",
        ))["items"]
        if any(t["type"] == "cpu" for r in apps if r["kind"] == "ScaledObject"
               for t in r["spec"].get("triggers", [])):
            kubectl("get", "--raw", "/apis/metrics.k8s.io/v1beta1/namespaces/lkm/pods",
                    "--request-timeout=15s")
    autoscaling.check_live(apps, hpas, scaled)


def wait_rps(apps: list[dict], *, timeout: int = 300) -> None:
    pending = rps_readiness.web_targets(apps)
    deadline = time.monotonic() + timeout
    while pending and time.monotonic() < deadline:
        control.check()
        for name in list(pending):
            query = rps_readiness.coverage_query(
                name, read_resource("deployment", name),
                read_resource("endpoints", name + "-headless"),
            )
            if query is None:
                continue
            path = (
                "/api/v1/namespaces/lkm/services/prometheus:9090/proxy/api/v1/query?query="
                + quote(query, safe="")
            )
            try:
                response = json.loads(kubectl("get", "--raw", path, "--request-timeout=15s"))
                if rps_readiness.covered(response):
                    pending.remove(name)
                    print(f"RPS 就绪 {name}", flush=True)
            except (subprocess.CalledProcessError, ValueError):
                pass  # Retry transient Prometheus/scrape startup; never substitute zero.
        if pending:
            time.sleep(5)
    if pending:
        raise RuntimeError("当前 HTTP Pod 的 RPS 数据未就绪: " + ", ".join(sorted(pending)))


def deploy(
    docs: list[dict], *, overlay: str, preview: bool = False, bundle: dict | None = None,
) -> None:
    docs = copy.deepcopy(docs)
    if bundle is not None:
        if bundle.get("overlay") != overlay:
            raise ValueError("release bundle overlay does not match the requested target")
        release_bundle.pin_images(docs, bundle)
    infra, jobs, apps = split(docs)
    init_jobs = {
        r["metadata"]["name"]: r for r in infra
        if r["kind"] == "Job" and r["metadata"]["name"] in INIT_JOBS
    }
    count_init = sum(
        1 for r in infra if r["kind"] == "Job" and r["metadata"]["name"] in INIT_JOBS
    )
    if count_init != len(init_jobs):
        raise ValueError("重复的初始化 Job")
    if set(init_jobs) != set(INIT_JOBS):
        raise ValueError("清单必须包含 minio-init Job")
    infra = [r for r in infra if not (
        r["kind"] == "Job" and r["metadata"]["name"] in INIT_JOBS
    )]
    prepare_apps(apps, jobs, local=overlay == "kind" and not preview)
    scaling = autoscaling.targets(apps)
    # Fixed-name ConfigMaps (envFrom and mounted files) must change the Pod
    # revision too; an unchanged image/template alone would leave old env alive.
    infra_targets = readiness.prepare(infra, configuration=docs)
    app_targets = readiness.prepare(apps, configuration=docs)
    print(
        f"{overlay} 依赖 {len(infra)} 项就绪 → minio-init → "
        f"迁移 {', '.join(jobs)} → 应用 {len(apps)} 项"
    )
    for name in (name for name in MIGRATIONS if name in jobs):
        ref = image(jobs[name])
        print(f"{name} 使用 {ref}", flush=True)
        tag = ref.rsplit("/", 1)[-1].partition(":")[2]
        if not preview and overlay != "kind" and tag in {"", "latest"}:
            raise ValueError(
                f"{ref} 未固定版本，请在生产 overlay 中将 latest 替换为发布标签或摘要"
            )
    if preview:
        return

    with control.hold(kubectl, overlay) as session:
        finished = previous_jobs()
        ensure_redis_storage(infra)
        ensure_rabbitmq(infra)
        ensure_stateful_transitions(infra)
        ensure_livekit(infra)
        ensure_bot(apps)
        ensure_blog_storage(apps)
        ensure_chat(docs)
        ensure_shared_volume(docs)
        ensure_autoscalers(apps)
        if overlay == "kind":
            # 旧版 base 曾把 Sentinel 控制器带入 kind。先停掉旧写入方，
            # 再让 selector Service 交回 Kubernetes 自动维护 Endpoints。
            session.write(
                "delete", "deployment",
                "--selector=app.kubernetes.io/name=redis-master-controller,"
                "app.kubernetes.io/part-of=lkm",
                "--ignore-not-found", "--wait", "--timeout=2m",
            )
        session.phase("infrastructure")
        apply(infra)
        wait_dependencies(infra, infra_targets)
        for name in INIT_JOBS:
            session.phase("init:" + name)
            run_job(init_jobs[name], finished.get(name))
        for name in (name for name in MIGRATIONS if name in jobs):
            session.phase("migration:" + name)
            run_job(jobs[name], finished.get(name))
        session.phase("replica-ownership")
        autoscaling.handoff(apps, scaling, read=read_resource, write=session.write)
        session.phase("applications")
        apply(apps)
        wait_workloads(app_targets)
        wait_workloads([t for t in infra_targets if t.kind == "Deployment"])
        session.phase("rps-readiness")
        wait_rps(apps)
        session.phase("complete")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("overlay", choices=("kind", "prod", "rabbitmq", "rabbitmq-tls", "chat-migration", "chat-cutover"))
    parser.add_argument("--bundle", type=Path, help="固定源码与双镜像 digest 的发布清单")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="发布到当前 kubectl 上下文")
    mode.add_argument("--status", action="store_true", help="只读取发布锁和初始化/迁移 Job 状态")
    args = parser.parse_args()
    if args.status:
        print(json.dumps(release_report(), ensure_ascii=False, indent=2))
        return
    if args.apply and args.overlay != "kind" and args.bundle is None:
        parser.error("生产发布必须提供 --bundle，固定两仓源码和两个镜像 digest")
    bundle = release_bundle.load(
        args.bundle, repo=Path(__file__).resolve().parents[2], overlay=args.overlay,
    ) if args.bundle else None
    raw = subprocess.check_output([
        KUBECTL, "kustomize", str(OVERLAYS / args.overlay),
        "--load-restrictor", "LoadRestrictionsNone",
    ])
    docs = list(yaml.safe_load_all(raw))
    deploy(docs, overlay=args.overlay, preview=not args.apply, bundle=bundle)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, terminate)
    try:
        main()
    except ReleaseInterrupted:
        print("收到终止信号，已停止本地发布；集群中的 Job 可能仍在运行", file=sys.stderr)
        sys.exit(143)
    except KeyboardInterrupt:
        print("发布已中断；集群中的 Job 可能仍在运行", file=sys.stderr)
        sys.exit(130)
    except (RuntimeError, ValueError, subprocess.CalledProcessError, yaml.YAMLError) as exc:
        sys.exit(str(exc))
