"""The breaking blog column rename cannot run below old business processes."""

import pytest

from deploy.k8s import release


def test_blog_migration_requires_legacy_deployment_and_pods_to_stop(monkeypatch):
    desired = {"kind": "Deployment", "metadata": {"name": "backend"},
               "spec": {"template": {"metadata": {"annotations": {
                   "lkm.dev/blog-storage": "postgres-v1"
               }}}}}
    current = {"spec": {"replicas": 0}, "status": {"replicas": 1}}
    monkeypatch.setattr(release, "read_resource", lambda *_: current)
    with pytest.raises(RuntimeError, match="Stop legacy"):
        release.ensure_blog_storage([desired])
    current["status"]["replicas"] = 0
    release.ensure_blog_storage([desired])
    current["spec"] = {"replicas": 3, **desired["spec"]}
    release.ensure_blog_storage([desired])


def test_bot_rollout_frees_a_node_before_scheduling_replacement():
    from pathlib import Path
    import yaml

    root = Path(__file__).resolve().parents[1]
    docs = list(yaml.safe_load_all((root / "deploy/k8s/base/app/lkmbot.yaml").read_text()))
    deployment = next(doc for doc in docs if doc["kind"] == "Deployment")
    assert deployment["spec"]["strategy"]["rollingUpdate"] == {
        "maxUnavailable": 1, "maxSurge": 0,
    }
    assert deployment["spec"]["replicas"] >= 2
    pod = deployment["spec"]["template"]["spec"]
    anti = pod["affinity"]["podAntiAffinity"]
    assert "requiredDuringSchedulingIgnoredDuringExecution" not in anti
    spread = pod["topologySpreadConstraints"][0]
    assert spread["maxSkew"] == 1
    assert spread["whenUnsatisfiable"] == "DoNotSchedule"
    assert spread["nodeTaintsPolicy"] == "Honor"
    pdb = next(doc for doc in docs if doc["kind"] == "PodDisruptionBudget")
    assert pdb["spec"]["minAvailable"] >= 1
