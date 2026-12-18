"""Exercise the rendered overlays and the release barrier without a cluster."""

import copy
import base64
import json
import shutil
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

from deploy.k8s.rabbitmq_credentials import build_credentials, operator_secret
from deploy.k8s.autoscaling import LAST_APPLIED

ROOT = Path(__file__).resolve().parents[1]
K8S = ROOT / "deploy/k8s"

pytestmark = pytest.mark.skipif(
    shutil.which("kubectl") is None, reason="需要 kubectl kustomize"
)


@pytest.fixture(scope="module")
def overlays():
    return {
        name: list(yaml.safe_load_all(subprocess.check_output([
            "kubectl", "kustomize", str(K8S / "overlays" / name),
            "--load-restrictor", "LoadRestrictionsNone",
        ])))
        for name in ("kind", "prod", "rabbitmq", "rabbitmq-tls")
    }


def resources(docs, kind):
    return {r["metadata"]["name"]: r for r in docs if r["kind"] == kind}


def with_real_site(docs):
    """把 overlay 里的占位域名换成真实域名，供走完整 ``deploy()`` 的用例使用。

    仓库里的 prod overlay 刻意保留 ``community.example`` 占位（正式域名上线前才填），
    而发布器的 ``ensure_site_identity`` 会**在 apply 之前**拒绝任何占位域名——这正是
    它要防的「占位静默带上线」。因此这些用例必须先换成自洽的真实域名，否则会在
    站点身份门禁处提前失败，测不到它们各自要验的迁移/扩缩/交接语义。

    换名是整体字符串替换：网关域名、站点身份组、证书键名与挂载路径同源派生，
    一次替换即保持自洽。
    """
    return json.loads(
        json.dumps(docs)
        .replace(":latest", ":v1.2.3")
        .replace("community.example", "lkm.test")
    )


def test_chat_and_cache_configuration_is_usable_in_each_overlay(overlays):
    for overlay, docs in overlays.items():
        local = overlay == "kind"
        config = resources(docs, "ConfigMap")["lkm-config"]
        data = config["data"]
        assert not any(key.startswith("LKM_") for key in config["metadata"])
        assert data["LKM_CENTRIFUGO_URL"] == "http://centrifugo:8000"
        chat = resources(docs, "Deployment")["centrifugo"]
        assert chat["spec"]["replicas"] == (1 if local else 2)
        env = {item["name"]: item for item in chat["spec"]["template"]["spec"]["containers"][0]["env"]}
        origins = env["CENTRIFUGO_CLIENT_ALLOWED_ORIGINS"]["valueFrom"]["configMapKeyRef"]["key"]
        assert data[origins] and ("localhost" in data[origins]) == local
        assert all(origin.startswith("https://") and "," not in origin
                   for origin in data[origins].split())
        address = env["CENTRIFUGO_ENGINE_REDIS_ADDRESS"]["value"]
        if local:
            assert address == "redis://redis:6379"
            assert not data.get("LKM_REDIS_SENTINEL_HOSTS_SECONDARY")
        else:
            assert "rfs-redis-realtime:26379" in address
            assert data["LKM_REDIS_SENTINEL_HOSTS_SECONDARY"] == "rfs-redis-cache:26379"
            cache = resources(docs, "RedisFailover")["redis-cache"]
            assert "maxmemory-policy noeviction" in cache["spec"]["redis"]["customConfig"]


@pytest.mark.parametrize("overlay,replicas", [("kind", 0), ("prod", 1)])
def test_chat_gate_rejects_insufficient_replicas(release, overlays, overlay, replicas):
    docs = copy.deepcopy(overlays[overlay])
    resources(docs, "Deployment")["centrifugo"]["spec"]["replicas"] = replicas
    with patch.object(release, "read_secret") as read, pytest.raises(RuntimeError, match="Centrifugo replicas"):
        release.ensure_chat(docs, overlay=overlay)
    read.assert_not_called()


@pytest.mark.parametrize("overlay", ["kind", "prod"])
def test_chat_gate_still_rejects_missing_keys(release, overlays, overlay):
    with patch.object(release, "read_secret", return_value={}), pytest.raises(RuntimeError, match="LKM_CENTRIFUGO_TOKEN_SECRET"):
        release.ensure_chat(overlays[overlay], overlay=overlay)


def test_only_rabbitmq_scales_queue_consumers(overlays):
    for name in ("kind", "prod"):
        assert not any(r["apiVersion"].startswith("keda.sh/") for r in overlays[name])
    docs = overlays["rabbitmq"]
    expected = {
        "worker": {"jobs", "user-invalidate", "audit", "audit-permission"},
        "worker-send": {"send"},
        "worker-notify": {"notify"},
        "worker-notification": {"notification"},
        "worker-content-index": {"content-index"},
        "worker-dlq": {"dlq-persist"},
        "worker-points-reward": {"points-reward"},
        "worker-points-stats": {"points-stats"},
        "worker-points-tasks": {"points-tasks"},
    }
    auth = resources(docs, "TriggerAuthentication")["rabbitmq-auth"]
    assert auth["spec"]["secretTargetRef"] == [
        {"parameter": "username", "name": "lkm-secrets", "key": "RABBITMQ_DEFAULT_USER"},
        {"parameter": "password", "name": "lkm-secrets", "key": "RABBITMQ_DEFAULT_PASS"},
    ]
    scalers = {name: item for name, item in resources(docs, "ScaledObject").items()
               if item["metadata"].get("labels", {}).get("app.kubernetes.io/component") == "worker"}
    assert set(scalers) == set(expected)
    for name, queues in expected.items():
        spec = scalers[name]["spec"]
        assert spec["scaleTargetRef"]["name"] == name
        assert name in resources(docs, "Deployment")
        assert 2 <= spec["minReplicaCount"] < spec["maxReplicaCount"]
        assert {t["metadata"]["queueName"] for t in spec["triggers"]} == {
            f"lkm.{q}" for q in queues
        }
        for trigger in spec["triggers"]:
            assert trigger["type"] == "rabbitmq"
            assert trigger["metadata"]["host"] == "amqp://rabbitmq.lkm.svc.cluster.local:5672/"
            assert trigger["metadata"]["mode"] == "QueueLength"
            assert trigger["authenticationRef"]["name"] == "rabbitmq-auth"


def test_hpa_and_keda_limit_downscale_during_worker_drain(overlays):
    for docs in overlays.values():
        drain = int(resources(docs, "ConfigMap")["lkm-config"]["data"][
            "LKM_WORKER_SHUTDOWN_TIMEOUT_S"
        ])
        policies = [r["spec"]["behavior"] for r in docs
                    if r["kind"] == "HorizontalPodAutoscaler"]
        for scaler in resources(docs, "ScaledObject").values():
            advanced = scaler["spec"]["advanced"]
            assert advanced["restoreToOriginalReplicaCount"] is False
            policies.append(advanced["horizontalPodAutoscalerConfig"]["behavior"])
        assert policies
        for behavior in policies:
            down = behavior["scaleDown"]
            assert down["stabilizationWindowSeconds"] >= drain
            cap, = down["policies"]
            assert cap["type"] == "Pods" and cap["value"] == 1
            assert cap["periodSeconds"] >= 60
            assert behavior["scaleUp"]["stabilizationWindowSeconds"] == 0


def test_web_rps_uses_one_keda_controller_and_private_per_pod_metrics(overlays):
    for overlay in ("rabbitmq", "rabbitmq-tls"):
        docs = overlays[overlay]
        assert set(resources(docs, "HorizontalPodAutoscaler")) == {"lkmbot"}
        assert resources(docs, "Deployment")["prometheus"]["spec"]["replicas"] == 1
        for name in ("backend", "auth"):
            scaler = resources(docs, "ScaledObject")[name]
            assert scaler["spec"]["advanced"]["horizontalPodAutoscalerConfig"]["name"] == name
            triggers = {t["type"]: t for t in scaler["spec"]["triggers"]}
            assert set(triggers) == {"cpu", "prometheus"}
            assert triggers["prometheus"]["metadata"]["ignoreNullValues"] == "false"
            assert "or vector(0)" not in triggers["prometheus"]["metadata"]["query"]
            service = resources(docs, "Service")[name + "-headless"]["spec"]
            assert service["clusterIP"] == "None"
            assert service["ports"][0]["port"] == 9100


def test_rabbitmq_cluster_has_network_storage_and_supported_credentials(overlays):
    cluster = resources(overlays["rabbitmq"], "RabbitmqCluster")["rabbitmq"]
    spec = cluster["spec"]
    assert spec["replicas"] == 3
    assert spec["secretBackend"] == {"externalSecret": {"name": "rabbitmq-user"}}
    assert "additionalUsers" not in spec["rabbitmq"]
    assert spec["persistence"]["storageClassName"] == "longhorn"
    assert spec["resources"]["requests"]["memory"] == spec["resources"]["limits"]["memory"]
    rule, = spec["affinity"]["podAntiAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"]
    assert rule["topologyKey"] == "kubernetes.io/hostname"
    assert rule["labelSelector"]["matchLabels"] == {"app.kubernetes.io/name": "rabbitmq"}
    assert "default_queue_type = quorum" in spec["rabbitmq"]["additionalConfig"]
    pdb = resources(overlays["rabbitmq"], "PodDisruptionBudget")["rabbitmq"]["spec"]
    assert pdb["minAvailable"] == 2
    assert pdb["selector"] == rule["labelSelector"]


def test_worker_replica_isolation_and_drain(overlays):
    docs = overlays["rabbitmq"]
    budgets = resources(docs, "PodDisruptionBudget")
    for name, dep in resources(docs, "Deployment").items():
        if not name.startswith("worker"):
            continue
        spec = dep["spec"]
        assert spec["replicas"] == 2
        budget = budgets[name]["spec"]
        assert budget["selector"] == spec["selector"]
        assert budget["minAvailable"] == 1
        pod = spec["template"]["spec"]
        spread, = pod["topologySpreadConstraints"]
        assert spread["topologyKey"] == "kubernetes.io/hostname"
        assert spread["labelSelector"] == spec["selector"]
        config = resources(docs, "ConfigMap")["lkm-config"]["data"]
        assert pod["terminationGracePeriodSeconds"] >= (
            int(config["LKM_WORKER_SHUTDOWN_TIMEOUT_S"]) + 30
        )
        container, = pod["containers"]
        # Queue consumers need TERM immediately; they have no Service to drain.
        assert "preStop" not in container.get("lifecycle", {})


def test_migration_and_runtime_modes(overlays):
    for docs in overlays.values():
        config = resources(docs, "ConfigMap")["lkm-config"]["data"]
        assert config["LKM_USE_ALEMBIC"] == "true"
        assert config["LKM_MIGRATE_ON_START"] == "false"
        assert config["LKM_WEB_WORKERS"] == "1"
        # Leave time after endpoint propagation and request drain for lifespan
        # cleanup, rather than letting kubelet kill the process mid-shutdown.
        for name in ("backend", "auth"):
            pod = resources(docs, "Deployment")[name]["spec"]["template"]["spec"]
            assert pod["terminationGracePeriodSeconds"] > (
                10 + int(config["LKM_WEB_SHUTDOWN_TIMEOUT"])
            )
        for name, app in (("migrate-auth", "auth"), ("migrate-biz", "backend")):
            job = resources(docs, "Job")[name]
            assert job["spec"]["template"]["spec"]["terminationGracePeriodSeconds"] == 120
            container, = job["spec"]["template"]["spec"]["containers"]
            runtime = resources(docs, "Deployment")[app]
            assert container["image"] == runtime["spec"]["template"]["spec"]["containers"][0]["image"]
            assert {e["name"]: e["value"] for e in container["env"]} == {
                "LKM_USE_ALEMBIC": "true", "LKM_MIGRATE_ON_START": "true",
            }


@pytest.mark.parametrize("overlay", ["kind", "prod", "rabbitmq"])
def test_shared_file_volume_and_avatar_storage(overlays, overlay):
    docs = overlays[overlay]
    config = resources(docs, "ConfigMap")["lkm-config"]["data"]
    pvc = resources(docs, "PersistentVolumeClaim")["lkm-backend-data"]
    mode = "ReadWriteOnce" if overlay == "kind" else "ReadWriteMany"
    assert pvc["spec"]["accessModes"] == [mode]
    if overlay != "kind":
        assert pvc["spec"]["storageClassName"] == "longhorn"
    assert config["LKM_REDIS_URL"] or config.get("LKM_REDIS_SENTINEL_HOSTS")
    deployments = resources(docs, "Deployment")
    for name in ("backend", "worker", "worker-points-reward",
                 "worker-points-stats", "worker-points-tasks"):
        pod = deployments[name]["spec"]["template"]["spec"]
        assert pod["securityContext"]["fsGroup"] == 10001
        volumes = {v["name"]: v for v in pod["volumes"]}
        mounts = pod["containers"][0]["volumeMounts"]
        data = next(m for m in mounts if m["mountPath"] == "/data")
        assert not data.get("readOnly")
        claim = volumes[data["name"]]["persistentVolumeClaim"]
        assert claim["claimName"] == "lkm-backend-data"

    auth = deployments["auth"]["spec"]["template"]["spec"]["containers"][0]
    assert {"configMapRef": {"name": "lkm-config"}} in auth["envFrom"]
    assert {"secretRef": {"name": "lkm-secrets"}} in auth["envFrom"]
    assert config["LKM_STORAGE_BACKEND"] == "s3"
    assert config["LKM_S3_ENDPOINT_URL"] == "http://minio:9000"
    assert config["LKM_S3_BUCKET"]


def test_kind_uses_ordered_release():
    # The setup script must reach the same gate after preparing images and Secrets.
    script = (K8S / "overlays/kind/setup.sh").read_text()
    assert "release.py kind --apply" in script
    assert "kustomize deploy/k8s/overlays/kind" not in script


def test_patroni_and_backup_share_storage_and_use_explicit_startup(overlays):
    for name, docs in overlays.items():
        spec = resources(docs, "StatefulSet")["postgres"]["spec"]
        pod = spec["template"]["spec"]
        containers = {c["name"]: c for c in pod["containers"]}
        main, backup = containers["postgres"], containers["backup"]
        assert main["command"] == ["python3", "/etc/patroni/start.py"]
        assert backup["command"] == ["python3", "/etc/patroni/backup_server.py"]
        assert backup["ports"] == [{"name": "backup-metrics", "containerPort": 9790}]
        for container in (main, backup):
            mounts = {m["name"]: m["mountPath"] for m in container["volumeMounts"]}
            assert mounts["data"] == "/home/postgres/pgdata"
            assert mounts["sockets"] == "/var/run/postgresql"
            assert mounts["backup-work"] == "/tmp/pgbackrest"
            assert mounts["backup-ca"] == "/etc/pgbackrest/tls"
        assert main["livenessProbe"]["httpGet"]["path"] == "/liveness"
        assert main["readinessProbe"]["httpGet"]["path"] == "/readiness"
        env = {e["name"]: e.get("value") for e in main["env"]}
        assert "SPILO_CONFIGURATION" not in env
        assert env["LKM_PG_SYNCHRONOUS_MODE"] == ("false" if name == "kind" else "true")
        assert resources(docs, "Service")["postgres-headless"]["spec"]["publishNotReadyAddresses"]


def test_minio_separates_peer_dns_from_ready_client_endpoints(overlays):
    for docs in overlays.values():
        services = resources(docs, "Service")
        assert services["minio"]["spec"].get("clusterIP") != "None"
        peer = services["minio-headless"]["spec"]
        assert peer["clusterIP"] == "None" and peer["publishNotReadyAddresses"]
        spec = resources(docs, "StatefulSet")["minio"]["spec"]
        assert spec["serviceName"] == "minio-headless"
        main, proxy = spec["template"]["spec"]["containers"]
        drives = len([a for a in main["args"] if ".minio-headless." in a])
        env = {e["name"]: e.get("value") for e in main["env"]}
        assert drives == int(env["MINIO_ERASURE_SET_DRIVE_COUNT"]) == 9
        parity = int(env["MINIO_STORAGE_CLASS_STANDARD"].split(":")[1])
        data = drives - parity
        write_quorum = data + int(data == parity)
        # One node's drives and one additional drive may fail simultaneously.
        assert drives - (drives // spec["replicas"]) - 1 >= write_quorum
        assert main["startupProbe"]
        assert proxy["name"] == "backup-tls"
        assert services["minio-backup"]["spec"]["ports"][0]["port"] == 9443
        init = resources(docs, "Job")["minio-init"]["spec"]["template"]["spec"]
        assert init["containers"][0]["image"].startswith("minio/mc:")


def test_pulsar_waits_for_namespace_initialization_before_pod_ready(overlays):
    for overlay in ("kind", "prod"):
        pod = resources(overlays[overlay], "StatefulSet")["pulsar"]["spec"]["template"]["spec"]
        init = next(c for c in pod["containers"] if c["name"] == "pulsar-init")
        assert init["readinessProbe"]["exec"]["command"][-1] == "test -f /tmp/lkm-pulsar-ready"
        script = init["args"][0]
        marker = script.index("touch /tmp/lkm-pulsar-ready")
        assert script.index("get-schema-validation-enforce") < marker < script.index("exec sleep infinity")


def test_production_stateful_storage_and_workloads_use_separate_nodes(overlays):
    for name in ("prod", "rabbitmq"):
        docs = overlays[name]
        workloads = {
            **{k: v for k, v in resources(docs, "StatefulSet").items()
               if k in {"postgres", "minio"}},
            **{k: v for k, v in resources(docs, "Deployment").items()
               if k in {"apisix", "clamav"}},
        }
        for app, workload in workloads.items():
            pod = workload["spec"]["template"]["spec"]
            rule, = pod["affinity"]["podAntiAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"]
            assert rule["labelSelector"]["matchLabels"] == {"app.kubernetes.io/name": app}
            if workload["kind"] == "StatefulSet":
                for claim in workload["spec"]["volumeClaimTemplates"]:
                    assert claim["spec"]["storageClassName"] == "longhorn"


def test_redis_endpoint_controller_only_runs_with_sentinel(overlays):
    kind = overlays["kind"]
    assert "redis-master-controller" not in resources(kind, "Deployment")
    assert "redis" not in resources(kind, "Endpoints")
    assert resources(kind, "Service")["redis"]["spec"]["selector"]
    for overlay in ("prod", "rabbitmq"):
        docs = overlays[overlay]
        assert not resources(docs, "Service")["redis"]["spec"].get("selector")
        endpoint = resources(docs, "Endpoints")["redis"]
        assert "subsets" not in endpoint
        role = resources(docs, "Role")["redis-master-controller"]
        assert role["rules"] == [{
            "apiGroups": [""], "resources": ["endpoints"],
            "resourceNames": ["redis"], "verbs": ["get", "patch"],
        }]
        dep = resources(docs, "Deployment")["redis-master-controller"]
        assert dep["spec"]["replicas"] == 1
        assert dep["spec"]["strategy"]["type"] == "Recreate"
        container, = dep["spec"]["template"]["spec"]["containers"]
        assert "--healthcheck" in container["readinessProbe"]["exec"]["command"]
        assert "--liveness" in container["livenessProbe"]["exec"]["command"]


@pytest.mark.parametrize("overlay", ["prod", "rabbitmq"])
def test_sentinel_topology_keeps_data_and_separates_each_group(overlays, overlay):
    groups = resources(overlays[overlay], "RedisFailover")
    assert set(groups) == {"redis-core", "redis-cache", "redis-realtime"}
    assert not resources(overlays["kind"], "RedisFailover")
    for name, group in groups.items():
        spec = group["spec"]
        assert spec["redis"]["replicas"] == 2
        assert spec["sentinel"]["replicas"] == 3
        storage = spec["redis"]["storage"]
        assert storage["keepAfterDeletion"] is True
        assert "emptyDir" not in storage
        pvc = storage["persistentVolumeClaim"]["spec"]
        assert pvc["storageClassName"] == "longhorn"
        assert pvc["accessModes"] == ["ReadWriteOnce"]
        assert pvc["resources"]["requests"]["storage"] == "10Gi"
        config = spec["redis"]["customConfig"]
        assert "appendonly yes" in config
        assert "appendfsync everysec" in config
        # Cache CAS epochs must survive memory pressure too.
        assert "maxmemory-policy noeviction" in config
        assert spec["redis"]["terminationGracePeriod"] >= 60
        for role in ("redis", "sentinel"):
            settings = spec[role]
            assert settings["resources"]["requests"]["memory"]
            terms = settings["affinity"]["podAntiAffinity"][
                "requiredDuringSchedulingIgnoredDuringExecution"
            ]
            term, = terms
            assert term["topologyKey"] == "kubernetes.io/hostname"
            labels = term["labelSelector"]["matchLabels"]
            assert labels == {
                "redisfailovers.databases.spotahome.com/name": name,
                "app.kubernetes.io/component": role,
            }
            # 只分开本套同角色 Pod，不能把九个 Sentinel 都要求放在不同节点。
            for other in groups:
                matches = all({
                    "redisfailovers.databases.spotahome.com/name": other,
                    "app.kubernetes.io/component": role,
                }.get(k) == v for k, v in labels.items())
                assert matches == (other == name)


@pytest.fixture
def release():
    from deploy.k8s import release
    return release


class Cluster:
    """Stand in for kubectl only. Record what would be submitted, in order."""

    def __init__(self, failure=None):
        self.events = []
        self.jobs = {}
        self.workloads = {}
        self.applied = {}
        self.hpas = {}
        self.scaled = {}
        self.lock = None
        self.job_records = {}
        self.serial = 0
        self.failure = failure

    def ready_workload(self, item):
        resource = copy.deepcopy(item)
        ref = f'{resource["kind"].lower()}/{resource["metadata"]["name"]}'
        previous = self.workloads.get(ref, {})
        if "replicas" not in resource["spec"]:
            original = json.loads(previous.get("metadata", {}).get(
                "annotations", {}
            ).get(LAST_APPLIED, "{}"))
            # Client apply resets an owned field to its API default if removed;
            # only a migrated baseline can retain the autoscaler's live count.
            resource["spec"]["replicas"] = (
                1 if "replicas" in original.get("spec", {})
                else previous.get("spec", {}).get("replicas", 1)
            )
        old_meta = previous.get("metadata", {})
        resource["metadata"]["uid"] = old_meta.get("uid", "uid:" + ref)
        resource["metadata"]["resourceVersion"] = str(
            int(old_meta.get("resourceVersion", "0")) + 1
        )
        resource["metadata"]["generation"] = 1
        replicas = resource["spec"].get("replicas", 1)
        resource["status"] = {
            "observedGeneration": 1, "replicas": replicas,
            "updatedReplicas": replicas, "readyReplicas": replicas,
            "availableReplicas": replicas,
        }
        self.workloads[ref] = resource

    def __call__(self, *args, data=None):
        action, target = args[:2]
        if action == "apply":
            for item in data["items"]:
                kind, name = item["kind"], item["metadata"]["name"]
                self.events.append(f"{kind}/{name}")
                self.applied[f"{kind}/{name}"] = copy.deepcopy(item)
                if kind in {"Deployment", "StatefulSet"}:
                    self.ready_workload(item)
                    self.workloads[f"{kind.lower()}/{name}"]["metadata"].setdefault(
                        "annotations", {}
                    )[LAST_APPLIED] = json.dumps(item)
                elif kind == "RedisFailover":
                    for role, workload, prefix in (
                        ("redis", "StatefulSet", "rfr"), ("sentinel", "Deployment", "rfs"),
                    ):
                        settings = item["spec"][role]
                        self.ready_workload({
                            "kind": workload, "metadata": {"name": f"{prefix}-{name}"},
                            "spec": {"replicas": settings["replicas"], "template": {
                                "metadata": {"annotations": settings["podAnnotations"]},
                            }},
                        })
                elif kind == "RabbitmqCluster":
                    self.ready_workload({
                        "kind": "StatefulSet", "metadata": {"name": f"{name}-server"},
                        "spec": {"replicas": item["spec"]["replicas"], "template": item[
                            "spec"
                        ]["override"]["statefulSet"]["spec"]["template"]},
                    })
                elif kind == "Certificate":
                    resource = copy.deepcopy(item)
                    resource["metadata"]["generation"] = 1
                    resource["status"] = {"conditions": [{
                        "type": "Ready", "status": "True", "observedGeneration": 1,
                    }]}
                    self.workloads[f"certificate/{name}"] = resource
                elif kind == "HorizontalPodAutoscaler":
                    self.hpas[name] = copy.deepcopy(item)
                elif kind == "ScaledObject":
                    current = copy.deepcopy(item)
                    current["metadata"]["uid"] = "scaled:" + name
                    self.scaled[name] = current
                    hpa_name = item["spec"].get("advanced", {}).get(
                        "horizontalPodAutoscalerConfig", {}
                    ).get("name", "keda-hpa-" + name)
                    self.hpas[hpa_name] = {
                        "metadata": {"name": hpa_name, "ownerReferences": [{
                            "kind": "ScaledObject", "name": name,
                            "uid": current["metadata"]["uid"], "controller": True,
                        }]},
                        "spec": {"scaleTargetRef": item["spec"]["scaleTargetRef"]},
                    }
                if kind == "Job":
                    assert name == "minio-init"
                    self.jobs[name] = "Complete"
        elif action == "create" and target == "-f":
            name = data["metadata"]["name"]
            self.serial += 1
            if data["kind"] == "ConfigMap":
                if self.lock is not None:
                    raise subprocess.CalledProcessError(1, "create lock")
                self.lock = copy.deepcopy(data)
                self.lock["metadata"].update(uid=f"lock-{self.serial}", resourceVersion="1")
                self.events.append("create configmap " + name)
                return json.dumps(self.lock)
            assert name not in self.jobs
            self.events.append(f"start/{name}")
            self.jobs[name] = "Failed" if name == self.failure else "Complete"
            self.job_records[name] = copy.deepcopy(data)
            self.job_records[name]["metadata"]["uid"] = f"job-{self.serial}"
            return json.dumps(self.job_records[name])
        elif action == "patch" and target.startswith("deployment/"):
            operations = json.loads(args[args.index("-p") + 1])
            current = self.workloads[target]
            for op in operations:
                if op["op"] == "test":
                    assert current["metadata"][op["path"].rsplit("/", 1)[1]] == op["value"]
            for op in operations:
                if op["op"] == "replace":
                    assert op["path"] == (
                        "/metadata/annotations/" + LAST_APPLIED.replace("/", "~1")
                    )
                    current["metadata"]["annotations"][LAST_APPLIED] = op["value"]
            current["metadata"]["resourceVersion"] = str(
                int(current["metadata"]["resourceVersion"]) + 1
            )
            self.events.append("handoff/" + target)
        elif action == "patch" and target == "configmap/lkm-release-lock":
            payload = json.loads(args[args.index("-p") + 1])
            assert payload["metadata"]["uid"] == self.lock["metadata"]["uid"]
            assert payload["metadata"]["resourceVersion"] == self.lock["metadata"]["resourceVersion"]
            self.lock["data"].update(payload["data"])
            self.lock["metadata"]["resourceVersion"] = str(int(self.lock["metadata"]["resourceVersion"]) + 1)
            self.events.append("phase/" + payload["data"]["phase"])
        elif action == "get":
            if target == "hpa":
                return json.dumps({"items": list(self.hpas.values())})
            if target == "scaledobjects.keda.sh":
                return json.dumps({"items": list(self.scaled.values())})
            if target == "--raw":
                return json.dumps({"status": "success", "data": {
                    "resultType": "vector", "result": [{"value": [1, "1"]}],
                }})
            if target in {"endpoints/backend-headless", "endpoints/auth-headless"}:
                name = target.split("/")[1].removesuffix("-headless")
                count = self.workloads["deployment/" + name]["spec"]["replicas"]
                return json.dumps({"subsets": [{"ports": [{"port": 9100}],
                    "addresses": [{"ip": f"10.10.0.{i + 1}"} for i in range(count)],
                }]})
            if target == "configmap/lkm-release-lock":
                return json.dumps(self.lock) if self.lock else ""
            if target in self.workloads:
                self.events.append("ready/" + target)
                return json.dumps(self.workloads[target])
            if target.startswith("secret/"):
                values = build_credentials("lkm", "test-pass", "")
                fields = operator_secret(values, "lkm")["stringData"] if target == "secret/rabbitmq-user" else {
                    "RABBITMQ_DEFAULT_USER": values["username"],
                    "RABBITMQ_DEFAULT_PASS": values["password"],
                    "LKM_RABBITMQ_URL": values["url"],
                    "LKM_LIVEKIT_API_KEY": "test-key",
                    "LKM_BOT_DATABASE_URL": "postgresql+psycopg://lkm_bot:test@postgres/lkm_bot",
                    "LKM_BOT_DASHBOARD_JWT_SECRET": "b" * 32,
                    "LKM_LIVEKIT_API_SECRET": "s" * 32,
                    "LIVEKIT_KEYS": "test-key: " + "s" * 32,
                    "LKM_CENTRIFUGO_TOKEN_SECRET": "t" * 32,
                    "LKM_CENTRIFUGO_SUBSCRIPTION_SECRET": "u" * 32,
                    "LKM_CENTRIFUGO_API_KEY": "c" * 32,
                }
                return json.dumps({"data": {
                    key: base64.b64encode(value.encode()).decode()
                    for key, value in fields.items()
                }})
            name = target.split("/")[1]
            if name not in self.jobs:
                assert "--ignore-not-found" in args
                return ""
            state = self.jobs[name]
            self.events.append(f"{state}/{name}")
            return json.dumps({
                "metadata": self.job_records.get(name, {"metadata": {
                    "uid": f"previous-{name}",
                    "labels": {"app.kubernetes.io/part-of": "lkm"},
                }})["metadata"],
                "status": {"conditions": [{"type": state, "status": "True"}]},
            })
        elif action == "delete" and target == "--raw":
            resource, name = args[2].rsplit("/", 2)[-2:]
            if resource == "configmaps":
                assert data["preconditions"] == {
                    "uid": self.lock["metadata"]["uid"],
                    "resourceVersion": self.lock["metadata"]["resourceVersion"],
                }
                self.lock = None
                self.events.append("delete configmap " + name)
            else:
                assert resource == "jobs"
                uid = self.job_records.get(name, {"metadata": {"uid": f"previous-{name}"}})["metadata"]["uid"]
                assert data["preconditions"]["uid"] == uid
                assert data["propagationPolicy"] == "Foreground"
                del self.jobs[name]
                self.job_records.pop(name, None)
                self.events.append("delete job " + name)
        else:
            self.events.append(" ".join(args))
        return ""


@pytest.mark.parametrize("existing", [
    [],
    [{"metadata": {"name": "old-data"}, "spec": {}}],
    [{"metadata": {"name": "redis-core-data"}, "spec": {
        "storageClassName": "local-path", "accessModes": ["ReadWriteOnce"],
    }}],
    [{"metadata": {"name": "redis-core-data"}, "spec": {
        "storageClassName": "longhorn", "accessModes": ["ReadWriteMany"],
    }}],
    [{"metadata": {"name": "redis-core-data"}, "spec": {
        "storageClassName": "longhorn", "accessModes": ["ReadWriteOnce"],
        "resources": {"requests": {"storage": "5Gi"}},
    }}],
])
def test_redis_volume_migration_stops_before_any_apply(release, overlays, existing):
    cluster = Cluster()

    def command(*args, **kwargs):
        if args[:2] == ("get", "statefulset/rfr-redis-core"):
            return json.dumps({"spec": {"volumeClaimTemplates": existing}})
        return cluster(*args, **kwargs)

    with patch.object(release, "kubectl", command), pytest.raises(RuntimeError):
        docs = json.loads(json.dumps(overlays["rabbitmq"]).replace(":latest", ":v1"))
        release.deploy(docs, overlay="rabbitmq")
    assert "StatefulSet/postgres" not in cluster.events
    assert "start/migrate-auth" not in cluster.events
    assert "Deployment/backend" not in cluster.events
    assert any(e.startswith("delete configmap") for e in cluster.events)


def test_existing_redis_pvc_can_be_reused(release, overlays):
    groups = resources(overlays["prod"], "RedisFailover")
    commands = []

    def command(*args):
        commands.append(args)
        name = args[1].removeprefix("statefulset/rfr-")
        claim = groups[name]["spec"]["redis"]["storage"]["persistentVolumeClaim"]
        return json.dumps({"spec": {"volumeClaimTemplates": [claim]}})

    with patch.object(release, "kubectl", command):
        release.ensure_redis_storage(list(groups.values()))
    assert len(commands) == 3


@pytest.mark.parametrize("problem", ["missing", "mismatch", "legacy", "storage"])
def test_rabbitmq_preflight_blocks_before_workload_changes(release, overlays, problem):
    cluster = Cluster()

    def command(*args, **kwargs):
        if args[:2] == ("get", "secret/rabbitmq-user"):
            if problem == "missing":
                return ""
            if problem == "mismatch":
                return json.dumps({"data": {"password": "b3RoZXI="}})
        if problem == "legacy" and args[:2] == ("get", "rabbitmqcluster/rabbitmq"):
            return json.dumps({"spec": {}})
        if problem == "storage" and args[:2] == ("get", "statefulset/rabbitmq-server"):
            return json.dumps({"spec": {"volumeClaimTemplates": [{
                "metadata": {"name": "persistence"},
                "spec": {"storageClassName": "local-path"},
            }]}})
        return cluster(*args, **kwargs)

    docs = json.loads(json.dumps(overlays["rabbitmq"]).replace(":latest", ":v1"))
    with patch.object(release, "kubectl", command), pytest.raises(RuntimeError):
        release.deploy(docs, overlay="rabbitmq")
    assert "StatefulSet/postgres" not in cluster.events
    assert "start/migrate-auth" not in cluster.events
    assert "Deployment/backend" not in cluster.events
    assert any(e.startswith("delete configmap") for e in cluster.events)


def test_fresh_jobs_gate_every_app_rollout(release, overlays):
    cluster = Cluster()
    cluster.jobs = {"migrate-auth": "Complete", "migrate-biz": "Failed"}
    docs = with_real_site(overlays["rabbitmq"])
    with patch.object(release, "kubectl", cluster):
        release.deploy(docs, overlay="rabbitmq")
    events = cluster.events
    auth = events.index("start/migrate-auth")
    biz = events.index("start/migrate-biz")
    assert events.index("StatefulSet/postgres") < auth
    for target in ("statefulset/postgres", "statefulset/minio", "statefulset/rabbitmq-server",
                   "statefulset/rfr-redis-core", "deployment/rfs-redis-core",
                   "deployment/redis-master-controller", "deployment/clamav"):
        assert events.index("ready/" + target) < events.index("start/minio-init")
    assert events.index("Complete/minio-init") < auth
    assert auth < events.index("Complete/migrate-auth", auth) < biz
    ready = events.index("Complete/migrate-biz", biz)
    for name in resources(overlays["rabbitmq"], "Deployment"):
        if name.startswith("worker") or name in {"backend", "auth", "prefect-worker"}:
            assert events.index(f"Deployment/{name}") > ready
    assert events.index("ScaledObject/worker-send") > ready
    assert events.index("TriggerAuthentication/rabbitmq-auth") < events.index("ScaledObject/worker-send")
    assert events.index("ScaledObject/backend") > ready


def test_kind_retires_legacy_controller_before_selector_service(release, overlays):
    cluster = Cluster()
    with patch.object(release, "kubectl", cluster):
        release.deploy(overlays["kind"], overlay="kind")
    retired = next(i for i, event in enumerate(cluster.events) if event.startswith(
        "delete deployment --selector=app.kubernetes.io/name=redis-master-controller,"
    ))
    assert retired < cluster.events.index("Service/redis")


def test_repeat_release_retains_hpa_and_keda_scale_without_writing_replicas(release, overlays):
    docs = with_real_site(overlays["rabbitmq"])
    original = copy.deepcopy(docs)
    cluster = Cluster()
    live_scales = {"backend": 8, "auth": 5, "worker-send": 7}
    deployments = resources(docs, "Deployment")
    for name, count in {**live_scales, "worker-outbox": 5}.items():
        initial = deployments[name]
        current = copy.deepcopy(initial)
        current["spec"]["replicas"] = count
        cluster.ready_workload(current)
        cluster.workloads[f"deployment/{name}"]["metadata"].setdefault(
            "annotations", {}
        )[LAST_APPLIED] = json.dumps(initial)
    with patch.object(release, "kubectl", cluster):
        release.deploy(docs, overlay="rabbitmq")
    for name, count in live_scales.items():
        assert cluster.workloads[f"deployment/{name}"]["spec"]["replicas"] == count
        assert "replicas" not in cluster.applied[f"Deployment/{name}"]["spec"]
        handoff = cluster.events.index("handoff/deployment/" + name)
        assert cluster.events.index("Complete/migrate-biz") < handoff
        assert handoff < cluster.events.index("Deployment/" + name)
    assert cluster.workloads["deployment/worker-outbox"]["spec"]["replicas"] == 2
    assert cluster.applied["Deployment/worker-notify"]["spec"]["replicas"] == 2
    assert docs == original


def test_replica_handoff_conflict_stops_before_application_apply(release, overlays):
    docs = with_real_site(overlays["rabbitmq"])
    cluster = Cluster()
    original = resources(docs, "Deployment")["backend"]
    current = copy.deepcopy(original)
    current["spec"]["replicas"] = 8
    cluster.ready_workload(current)
    cluster.workloads["deployment/backend"]["metadata"].setdefault(
        "annotations", {}
    )[LAST_APPLIED] = json.dumps(original)

    def conflict(*args, **kwargs):
        if args[:2] == ("patch", "deployment/backend"):
            raise subprocess.CalledProcessError(1, "conditional replica handoff")
        return cluster(*args, **kwargs)

    with patch.object(release, "kubectl", conflict):
        with pytest.raises(subprocess.CalledProcessError):
            release.deploy(docs, overlay="rabbitmq")
    assert "Complete/migrate-biz" in cluster.events
    assert "Deployment/backend" not in cluster.events
    assert cluster.workloads["deployment/backend"]["spec"]["replicas"] == 8
    assert cluster.lock is None


def test_release_rolls_fixed_name_config_consumers_with_the_same_image(release, overlays):
    from deploy.k8s import readiness

    docs = with_real_site(overlays["rabbitmq"])
    before, after = Cluster(), Cluster()
    with patch.object(release, "kubectl", before):
        release.deploy(docs, overlay="rabbitmq")
    config = resources(docs, "ConfigMap")["lkm-config"]["data"]
    config["LKM_WORKER_SHUTDOWN_TIMEOUT_S"] = "90"
    with patch.object(release, "kubectl", after):
        release.deploy(docs, overlay="rabbitmq")
    for name in ("backend", "auth", "worker"):
        old = before.workloads[f"deployment/{name}"]["spec"]["template"]
        new = after.workloads[f"deployment/{name}"]["spec"]["template"]
        assert old["spec"]["containers"][0]["image"] == (
            new["spec"]["containers"][0]["image"]
        )
        assert old["metadata"]["annotations"][readiness.CONFIGURATION] != (
            new["metadata"]["annotations"][readiness.CONFIGURATION]
        )


def test_minio_init_is_recreated_only_after_previous_job_finished(release, overlays):
    cluster = Cluster()
    cluster.jobs["minio-init"] = "Complete"
    with patch.object(release, "kubectl", cluster):
        release.deploy(overlays["kind"], overlay="kind")
    assert cluster.events.index("start/minio-init") < cluster.events.index("start/migrate-auth")


@pytest.mark.parametrize("target,live", [
    ("statefulset/postgres", {"spec": {
        "serviceName": "postgres-headless", "template": {"spec": {"containers": [{"name": "postgres"}]}},
    }}),
    ("statefulset/minio", {"spec": {"serviceName": "minio"}}),
    ("service/minio", {"spec": {"clusterIP": "None"}}),
])
def test_legacy_stateful_setup_requires_planned_migration(release, overlays, target, live):
    cluster = Cluster()

    def command(*args, **kwargs):
        if args[:2] == ("get", target):
            return json.dumps(live)
        return cluster(*args, **kwargs)

    with patch.object(release, "kubectl", command), pytest.raises(RuntimeError):
        release.deploy(overlays["kind"], overlay="kind")
    assert "StatefulSet/postgres" not in cluster.events
    assert "start/minio-init" not in cluster.events


def test_existing_local_backend_volume_cannot_be_rebound_as_shared(release, overlays):
    cluster = Cluster()

    def command(*args, **kwargs):
        if args[:2] == ("get", "pvc/lkm-backend-data"):
            return json.dumps({"spec": {
                "accessModes": ["ReadWriteOnce"], "storageClassName": "local-path",
            }})
        return cluster(*args, **kwargs)

    docs = json.loads(json.dumps(overlays["prod"]).replace(":latest", ":v1"))
    with patch.object(release, "kubectl", command), pytest.raises(RuntimeError):
        release.deploy(docs, overlay="prod")
    assert "StatefulSet/postgres" not in cluster.events


def test_livekit_production_signaling_and_sentinel_wiring(overlays):
    shared = yaml.safe_load((ROOT / "deploy/livekit/livekit.yaml").read_text())
    for overlay in ("prod", "rabbitmq", "rabbitmq-tls"):
        docs = overlays[overlay]
        maps = resources(docs, "ConfigMap")
        config_map = next(v for k, v in maps.items() if k.startswith("livekit-config-"))
        config = yaml.safe_load(config_map["data"]["livekit.yaml"])
        assert config["redis"] == {
            "sentinel_master_name": "mymaster", "sentinel_addresses": ["rfs-redis-core:26379"],
        }
        assert config["rtc"]["use_external_ip"] is True
        # Production changes Redis discovery and ICE addressing only.
        expected = copy.deepcopy(shared)
        expected["redis"] = config["redis"]
        expected["rtc"]["use_external_ip"] = True
        assert config == expected
        assert maps["lkm-config"]["data"]["LKM_LIVEKIT_PUBLIC_URL"] == "wss://community.example"
        service = resources(docs, "Service")["livekit"]["spec"]
        assert service["type"] == "ClusterIP"
        pod = resources(docs, "Deployment")["livekit"]["spec"]["template"]["spec"]
        assert pod["hostNetwork"] and pod["terminationGracePeriodSeconds"] == 3600


def test_cert_manager_projects_native_keys_and_uses_shared_backup_ca(overlays):
    docs = overlays["rabbitmq-tls"]
    certs = resources(docs, "Certificate")
    assert certs["lkm-community"]["spec"]["secretName"] == "lkm-community-tls"
    assert certs["lkm-minio-backup"]["spec"]["secretName"] == "lkm-minio-backup-tls"
    assert certs["lkm-internal-ca"]["spec"]["isCA"]
    assert "minio-backup" in certs["lkm-minio-backup"]["spec"]["dnsNames"]
    pod = resources(docs, "Deployment")["apisix"]["spec"]["template"]["spec"]
    cert_volume = next(v for v in pod["volumes"] if v["name"] == "certs")
    source, = cert_volume["projected"]["sources"]
    assert source["secret"]["name"] == "lkm-community-tls"
    assert {i["key"] for i in source["secret"]["items"]} == {"tls.crt", "tls.key"}
    for container in (pod["initContainers"][0], pod["containers"][0]):
        assert {"configMapRef": {"name": "lkm-gateway-config"}} in container["envFrom"]
    assert resources(docs, "ConfigMap")["lkm-gateway-config"]["data"][
        "APISIX_REDIS_MASTER"
    ] == "redis.lkm.svc.cluster.local"


@pytest.mark.parametrize("field,value", [
    ("LKM_LIVEKIT_API_SECRET", "short"), ("LIVEKIT_KEYS", "different: value"),
])
def test_livekit_missing_or_conflicting_credentials_block_release(release, overlays, field, value):
    cluster = Cluster()

    def command(*args, **kwargs):
        response = cluster(*args, **kwargs)
        if args[:2] == ("get", "secret/lkm-secrets"):
            secret = json.loads(response)
            secret["data"][field] = base64.b64encode(value.encode()).decode()
            return json.dumps(secret)
        return response

    docs = json.loads(json.dumps(overlays["prod"]).replace(":latest", ":v1"))
    with patch.object(release, "kubectl", command), pytest.raises(RuntimeError):
        release.deploy(docs, overlay="prod")
    assert "StatefulSet/postgres" not in cluster.events


@pytest.mark.parametrize("failure", ["migrate-auth", "migrate-biz"])
def test_failed_migration_stops_release(release, overlays, failure):
    cluster = Cluster(failure)
    with patch.object(release, "kubectl", cluster), pytest.raises(RuntimeError, match=failure):
        release.deploy(overlays["kind"], overlay="kind")
    if failure == "migrate-auth":
        assert "start/migrate-biz" not in cluster.events
    assert "Deployment/backend" not in cluster.events
    assert "Deployment/auth" not in cluster.events
    assert "Deployment/worker" not in cluster.events
    assert any(e.startswith("delete configmap") for e in cluster.events)


def test_never_replace_an_active_job(release, overlays):
    cluster = Cluster()
    cluster.jobs["migrate-biz"] = "Running"
    with patch.object(release, "kubectl", cluster), pytest.raises(RuntimeError):
        release.deploy(overlays["kind"], overlay="kind")
    assert cluster.jobs == {"migrate-biz": "Running"}
    assert "start/migrate-auth" not in cluster.events
    assert "StatefulSet/postgres" not in cluster.events


def test_incomplete_render_cannot_change_cluster(release, overlays):
    docs = [r for r in overlays["kind"] if r["metadata"]["name"] != "migrate-biz"]
    with patch.object(release, "kubectl") as command, pytest.raises(ValueError):
        release.deploy(docs, overlay="kind")
    command.assert_not_called()


def test_lock_conflict_cannot_unlock_another_release(release, overlays):
    with patch.object(release, "kubectl", side_effect=subprocess.CalledProcessError(1, "create")) as command:
        with pytest.raises(subprocess.CalledProcessError):
            release.deploy(overlays["kind"], overlay="kind")
    assert command.call_count == 1
    assert command.call_args.args[:2] == ("create", "-f")
    assert command.call_args.kwargs["data"]["kind"] == "ConfigMap"


def test_timeout_blocks_apps(release, overlays):
    cluster = Cluster()
    original_wait = release.wait_job

    def wait(name, *, uid):
        if name == "migrate-auth":
            with patch.object(release.time, "monotonic", side_effect=[0, 601]):
                original_wait(name, uid=uid)
        else:
            original_wait(name, uid=uid)

    with (
        patch.object(release, "kubectl", cluster),
        patch.object(release, "wait_job", side_effect=wait),
        pytest.raises(RuntimeError, match="migrate-auth"),
    ):
        release.deploy(overlays["kind"], overlay="kind")
    assert "start/migrate-biz" not in cluster.events
    assert "Deployment/backend" not in cluster.events


def test_dependency_failure_stops_before_init_and_migrations(release, overlays):
    cluster = Cluster()
    with (
        patch.object(release, "kubectl", cluster),
        patch.object(release, "wait_workloads", side_effect=RuntimeError("dependency timeout")),
        pytest.raises(RuntimeError, match="dependency timeout"),
    ):
        release.deploy(overlays["kind"], overlay="kind")
    assert "start/minio-init" not in cluster.events
    assert "start/migrate-auth" not in cluster.events
    assert "Deployment/backend" not in cluster.events
    assert any(e.startswith("delete configmap") for e in cluster.events)


@pytest.mark.parametrize("replace_uid", [True, False])
def test_replaced_migration_result_cannot_release_new_apps(release, overlays, replace_uid):
    cluster = Cluster()

    def command(*args, **kwargs):
        if args[:2] == ("get", "job/migrate-auth") and "migrate-auth" in cluster.job_records:
            meta = cluster.job_records["migrate-auth"]["metadata"]
            if replace_uid:
                meta["uid"] = "foreign-job"
            else:
                meta["annotations"][release.control.OWNER] = "foreign-owner"
        return cluster(*args, **kwargs)

    with patch.object(release, "kubectl", command), pytest.raises(RuntimeError):
        release.deploy(overlays["kind"], overlay="kind")
    assert "start/migrate-biz" not in cluster.events
    assert "Deployment/backend" not in cluster.events
    assert "migrate-auth" in cluster.jobs


def test_replaced_previous_job_is_not_deleted(release, overlays):
    cluster = Cluster()
    cluster.jobs["migrate-auth"] = "Complete"
    reads = 0

    def command(*args, **kwargs):
        nonlocal reads
        if args[:2] == ("get", "job/migrate-auth"):
            reads += 1
            if reads == 2:
                cluster.jobs["migrate-auth"] = "Running"
                cluster.job_records["migrate-auth"] = {"metadata": {
                    "uid": "new-job", "labels": {"app.kubernetes.io/part-of": "lkm"},
                }}
        return cluster(*args, **kwargs)

    with patch.object(release, "kubectl", command), pytest.raises(RuntimeError):
        release.deploy(overlays["kind"], overlay="kind")
    assert cluster.jobs["migrate-auth"] == "Running"
    assert "delete job migrate-auth" not in cluster.events
    assert "start/migrate-auth" not in cluster.events


def test_preview_only_needs_local_kustomize(release, monkeypatch):
    monkeypatch.setattr("sys.argv", ["release.py", "prod"])
    with patch.object(release, "kubectl") as command:
        release.main()
    command.assert_not_called()


def test_preview_keeps_rendered_input_unchanged(release, overlays):
    docs = copy.deepcopy(overlays["rabbitmq"])
    original = copy.deepcopy(docs)
    with patch.object(release, "kubectl") as command:
        release.deploy(docs, overlay="rabbitmq", preview=True)
    assert docs == original
    command.assert_not_called()


def test_status_reads_only_selected_release_fields_without_rendering(release, monkeypatch, capsys):
    cluster = Cluster()
    cluster.jobs["migrate-auth"] = "Running"
    monkeypatch.setattr("sys.argv", ["release.py", "kind", "--status"])
    with (
        patch.object(release, "kubectl", side_effect=cluster) as command,
        patch.object(release, "context", return_value="test-cluster"),
        patch.object(release.subprocess, "check_output") as render,
    ):
        release.main()
    report = json.loads(capsys.readouterr().out)
    assert report["context"] == "test-cluster" and report["lock"] is None
    assert next(j for j in report["jobs"] if j["name"] == "migrate-auth")["state"] == "Pending"
    assert all(call.args[0] == "get" for call in command.call_args_list)
    render.assert_not_called()


def test_duplicate_init_job_cannot_touch_cluster(release, overlays):
    docs = copy.deepcopy(overlays["kind"])
    docs.append(copy.deepcopy(resources(docs, "Job")["minio-init"]))
    with patch.object(release, "kubectl") as command, pytest.raises(ValueError, match="重复"):
        release.deploy(docs, overlay="kind")
    command.assert_not_called()


def test_production_rejects_unpinned_images(release, overlays):
    with patch.object(release, "kubectl") as command, pytest.raises(ValueError, match="latest"):
        release.deploy(overlays["kind"], overlay="prod")
    command.assert_not_called()


def test_job_and_runtime_must_use_same_image(release, overlays):
    docs = copy.deepcopy(overlays["kind"])
    job = resources(docs, "Job")["migrate-biz"]
    job["spec"]["template"]["spec"]["containers"][0]["image"] = "lkm-service:wrong"
    with patch.object(release, "kubectl", Cluster()), pytest.raises(ValueError, match="backend"):
        release.deploy(docs, overlay="kind")


def test_bot_ha_requires_shared_storage_keys_and_its_own_migration_gate(overlays, release):
    for overlay in ("prod", "rabbitmq", "rabbitmq-tls"):
        docs = overlays[overlay]
        bot = resources(docs, "Deployment")["lkmbot"]
        assert bot["spec"]["replicas"] == 2
        assert bot["spec"]["strategy"]["rollingUpdate"] == {"maxUnavailable": 1, "maxSurge": 0}
        pod = bot["spec"]["template"]["spec"]
        assert pod["terminationGracePeriodSeconds"] == 90
        assert pod["affinity"]["podAntiAffinity"]["preferredDuringSchedulingIgnoredDuringExecution"]
        assert pod["topologySpreadConstraints"][0]["maxSkew"] == 1
        assert resources(docs, "PersistentVolumeClaim")["lkmbot-shared-data"]["spec"]["accessModes"] == ["ReadWriteMany"]
        env = {item["name"]: item for item in pod["containers"][0]["env"]}
        assert env["LKM_BOT_HA"]["value"] == "true"
        assert env["LKM_BOT_MIGRATE_ON_START"]["value"] == "false"
        assert env["LKM_BOT_DASHBOARD_JWT_SECRET"]["valueFrom"]["secretKeyRef"]["key"] == "LKM_BOT_DASHBOARD_JWT_SECRET"
        _, jobs, _ = release.split(docs)
        assert "migrate-bot" in jobs
        broken = [item for item in docs if not (item["kind"] == "Job" and item["metadata"]["name"] == "migrate-bot")]
        with pytest.raises(ValueError, match="migrate-bot"):
            release.split(broken)
    assert resources(overlays["kind"], "Deployment")["lkmbot"]["spec"]["replicas"] == 0


def test_bot_cutover_refuses_a_running_sqlite_consumer(release, monkeypatch):
    current = {"spec": {"replicas": 1, "template": {"spec": {"containers": [{"env": []}]}}}}
    monkeypatch.setattr(release, "read_resource", lambda kind, name: current)
    monkeypatch.setattr(release, "read_secret", lambda name: {
        "LKM_BOT_DATABASE_URL": "postgresql+psycopg://lkm_bot:test@postgres/lkm_bot",
        "LKM_BOT_DASHBOARD_JWT_SECRET": "b" * 32,
    })
    desired = [{"kind": "Deployment", "metadata": {"name": "lkmbot"}, "spec": {"replicas": 2}}]
    with pytest.raises(RuntimeError, match="SQLite"):
        release.ensure_bot(desired)
    current["spec"]["replicas"] = 0
    release.ensure_bot(desired)


# ── 站点身份 / 网关证书发布门禁 ────────────────────────────────────────────
# 守的是「占位域名静默带上线」：prod overlay 的域名与证书键是 YAML 字面量，
# 改域名漏一处时不报任何错——APISIX 照常起来，只是多一个域名没证书，或 Passkey 的
# RP ID 与页面 origin 不符。故障只在真实用户面前出现，故必须在 apply 之前拦下。


def test_committed_prod_overlay_is_rejected_until_domains_are_real(release, overlays):
    """仓库里的 prod overlay 刻意保留占位；发布器必须拒绝，而不是放行。"""
    for overlay in ("prod", "rabbitmq", "rabbitmq-tls"):
        with pytest.raises(RuntimeError, match="网关域名仍是占位"):
            release.ensure_site_identity(overlays[overlay], overlay=overlay)


def test_kind_overlay_is_exempt_from_site_identity_gate(release, overlays):
    """kind 本来就是 localhost 验收环境，不能被门禁误杀。"""
    release.ensure_site_identity(overlays["kind"], overlay="kind")


def test_real_domains_with_matching_certificates_pass(release, overlays):
    docs = with_real_site(overlays["rabbitmq"])
    release.ensure_site_identity(docs, overlay="rabbitmq")


def test_missing_certificate_path_for_a_domain_blocks_release(release, overlays):
    docs = with_real_site(overlays["rabbitmq"])
    pod = resources(docs, "Deployment")["apisix"]["spec"]["template"]["spec"]
    volume = next(v for v in pod["volumes"] if v["name"] == "certs")
    volume["projected"]["sources"][0]["secret"]["items"] = [
        i for i in volume["projected"]["sources"][0]["secret"]["items"]
        if "privkey" not in i["path"]
    ]
    with pytest.raises(RuntimeError, match="证书路径"):
        release.ensure_site_identity(docs, overlay="rabbitmq")


def test_rp_id_must_be_registrable_suffix_of_gateway_domain(release, overlays):
    docs = with_real_site(overlays["rabbitmq"])
    resources(docs, "ConfigMap")["lkm-config"]["data"]["LKM_RP_ID"] = "old.test"
    with pytest.raises(RuntimeError, match="可注册域后缀"):
        release.ensure_site_identity(docs, overlay="rabbitmq")


def test_callback_host_drift_blocks_release(release, overlays):
    """换域名漏改回调：登录成功后会跳到不可达地址。"""
    docs = with_real_site(overlays["rabbitmq"])
    resources(docs, "ConfigMap")["lkm-config"]["data"]["LKM_FRONTEND_CALLBACK"] = (
        "https://old.test/login/success"
    )
    with pytest.raises(RuntimeError, match="不一致"):
        release.ensure_site_identity(docs, overlay="rabbitmq")


def test_empty_gateway_domains_blocks_release(release, overlays):
    docs = with_real_site(overlays["rabbitmq"])
    resources(docs, "ConfigMap")["lkm-gateway-config"]["data"]["APISIX_COMMUNITY_DOMAINS"] = ""
    with pytest.raises(RuntimeError, match="为空"):
        release.ensure_site_identity(docs, overlay="rabbitmq")
