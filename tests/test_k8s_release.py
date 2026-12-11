"""Exercise the rendered overlays and the release barrier without a cluster."""

import copy
import json
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
K8S = ROOT / "deploy/k8s"


@pytest.fixture(scope="module")
def overlays():
    return {
        name: list(yaml.safe_load_all(subprocess.check_output([
            "kubectl", "kustomize", str(K8S / "overlays" / name),
            "--load-restrictor", "LoadRestrictionsNone",
        ])))
        for name in ("kind", "prod", "rabbitmq")
    }


def resources(docs, kind):
    return {r["metadata"]["name"]: r for r in docs if r["kind"] == kind}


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
    scalers = resources(docs, "ScaledObject")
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
        assert pod["terminationGracePeriodSeconds"] == 30
        container, = pod["containers"]
        assert container["lifecycle"]["preStop"]["exec"]["command"][-1] == "sleep 10"


def test_migration_and_runtime_modes(overlays):
    for docs in overlays.values():
        config = resources(docs, "ConfigMap")["lkm-config"]["data"]
        assert config["LKM_USE_ALEMBIC"] == "true"
        assert config["LKM_MIGRATE_ON_START"] == "false"
        assert config["LKM_WEB_WORKERS"] == "1"
        for name, app in (("migrate-auth", "auth"), ("migrate-biz", "backend")):
            job = resources(docs, "Job")[name]
            container, = job["spec"]["template"]["spec"]["containers"]
            runtime = resources(docs, "Deployment")[app]
            assert container["image"] == runtime["spec"]["template"]["spec"]["containers"][0]["image"]
            assert {e["name"]: e["value"] for e in container["env"]} == {
                "LKM_USE_ALEMBIC": "true", "LKM_MIGRATE_ON_START": "true",
            }


@pytest.mark.parametrize("overlay", ["kind", "prod", "rabbitmq"])
def test_shared_repo_volume_and_avatar_storage(overlays, overlay):
    docs = overlays[overlay]
    config = resources(docs, "ConfigMap")["lkm-config"]["data"]
    pvc = resources(docs, "PersistentVolumeClaim")["lkm-backend-data"]
    mode = "ReadWriteOnce" if overlay == "kind" else "ReadWriteMany"
    assert pvc["spec"]["accessModes"] == [mode]
    assert config["LKM_BLOG_REPO_DIR"] == "/data/blog_repos"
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


@pytest.fixture
def release():
    from deploy.k8s import release
    return release


class Cluster:
    """Stand in for kubectl only. Record what would be submitted, in order."""

    def __init__(self, failure=None):
        self.events = []
        self.jobs = {}
        self.failure = failure

    def __call__(self, *args, data=None):
        action, target = args[:2]
        if action == "apply":
            for item in data["items"]:
                kind, name = item["kind"], item["metadata"]["name"]
                self.events.append(f"{kind}/{name}")
                if kind == "Job":
                    assert name == "minio-init"
                    self.jobs[name] = "Complete"
        elif action == "create" and target == "-f":
            name = data["metadata"]["name"]
            assert name not in self.jobs
            self.events.append(f"start/{name}")
            self.jobs[name] = "Failed" if name == self.failure else "Complete"
        elif action == "get":
            name = target.split("/")[1]
            if name not in self.jobs:
                assert "--ignore-not-found" in args
                return ""
            state = self.jobs[name]
            self.events.append(f"{state}/{name}")
            return json.dumps({
                "metadata": {"labels": {"app.kubernetes.io/part-of": "lkm"}},
                "status": {"conditions": [{"type": state, "status": "True"}]},
            })
        elif action == "delete" and target.startswith("job/"):
            del self.jobs[target.split("/")[1]]
        else:
            self.events.append(" ".join(args))
        return ""


def test_fresh_jobs_gate_every_app_rollout(release, overlays):
    cluster = Cluster()
    cluster.jobs = {"migrate-auth": "Complete", "migrate-biz": "Failed"}
    docs = json.loads(json.dumps(overlays["rabbitmq"]).replace(":latest", ":v1.2.3"))
    with patch.object(release, "kubectl", cluster):
        release.deploy(docs, overlay="rabbitmq")
    events = cluster.events
    auth = events.index("start/migrate-auth")
    biz = events.index("start/migrate-biz")
    assert events.index("StatefulSet/postgres") < auth
    assert events.index("Complete/minio-init") < auth
    assert auth < events.index("Complete/migrate-auth", auth) < biz
    ready = events.index("Complete/migrate-biz", biz)
    for name in resources(overlays["rabbitmq"], "Deployment"):
        if name.startswith("worker") or name in {"backend", "auth", "prefect-worker"}:
            assert events.index(f"Deployment/{name}") > ready
    assert events.index("ScaledObject/worker-send") > ready
    assert events.index("TriggerAuthentication/rabbitmq-auth") < events.index("ScaledObject/worker-send")
    assert events.index("HorizontalPodAutoscaler/backend") > ready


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
    assert command.call_args.args[:2] == ("create", "configmap")


def test_timeout_blocks_apps(release, overlays):
    cluster = Cluster()
    with (
        patch.object(release, "kubectl", cluster),
        patch.object(release.time, "monotonic", side_effect=[0, 1, 2, 603]),
        pytest.raises(RuntimeError, match="migrate-auth"),
    ):
        release.deploy(overlays["kind"], overlay="kind")
    assert "start/migrate-biz" not in cluster.events
    assert "Deployment/backend" not in cluster.events


def test_preview_only_needs_local_kustomize(release, monkeypatch):
    monkeypatch.setattr("sys.argv", ["release.py", "prod"])
    with patch.object(release, "kubectl") as command:
        release.main()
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
