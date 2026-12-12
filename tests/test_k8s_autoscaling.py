"""Replica ownership migration must not write a stale scale or reset it to one."""

import copy
import json
import subprocess

import pytest

from deploy.k8s import autoscaling


def resources(kind="HorizontalPodAutoscaler", name="backend"):
    workload = {
        "kind": "Deployment", "metadata": {"name": name},
        "spec": {"replicas": 2, "template": {"spec": {
            "containers": [{"name": "app", "image": "app:v2"}],
        }}},
    }
    spec = {"scaleTargetRef": {"name": name}}
    if kind == "HorizontalPodAutoscaler":
        spec.update(minReplicas=2, maxReplicas=10)
    else:
        spec.update(minReplicaCount=2, maxReplicaCount=10)
    return [workload, {"kind": kind, "metadata": {"name": "scaler"}, "spec": spec}]


class Api:
    def __init__(self, desired):
        self.current = copy.deepcopy(desired)
        self.current["spec"]["replicas"] = 8
        self.current["metadata"].update(uid="workload-1", resourceVersion="4")
        self.current["metadata"]["annotations"] = {
            autoscaling.LAST_APPLIED: json.dumps(desired), "operator-note": "keep",
        }
        self.writes = []
        self.resize_before_write = False
        self.replace_before_write = False

    def read(self, kind, name):
        assert kind == "deployment" and name == self.current["metadata"]["name"]
        return copy.deepcopy(self.current)

    def write(self, *args):
        self.writes.append(args)
        assert args[:3] == (
            "patch", "deployment/" + self.current["metadata"]["name"], "--type=json",
        )
        patch = json.loads(args[args.index("-p") + 1])
        if self.resize_before_write:
            self.current["spec"]["replicas"] = 9
            self.current["metadata"]["resourceVersion"] = "5"
        if self.replace_before_write:
            self.current["metadata"].update(uid="replacement", resourceVersion="5")
        for op in patch:
            if op["op"] == "test":
                field = op["path"].rsplit("/", 1)[-1]
                if op["value"] != self.current["metadata"][field]:
                    raise subprocess.CalledProcessError(1, "conditional handoff")
        replace, = [op for op in patch if op["op"] == "replace"]
        assert replace["path"] == (
            "/metadata/annotations/" + autoscaling.LAST_APPLIED.replace("/", "~1")
        )
        self.current["metadata"]["annotations"][autoscaling.LAST_APPLIED] = replace["value"]
        self.current["metadata"]["resourceVersion"] = "5"


@pytest.mark.parametrize("kind", ["HorizontalPodAutoscaler", "ScaledObject"])
def test_handoff_drops_only_apply_replica_ownership_without_touching_scale(kind):
    docs = resources(kind)
    api = Api(docs[0])
    original = copy.deepcopy(docs[0])
    autoscaling.handoff(docs, autoscaling.targets(docs), read=api.read, write=api.write)
    assert "replicas" not in docs[0]["spec"]
    assert api.current["spec"]["replicas"] == 8
    recorded = json.loads(api.current["metadata"]["annotations"][autoscaling.LAST_APPLIED])
    original["spec"].pop("replicas")
    assert recorded == original
    assert api.current["metadata"]["annotations"]["operator-note"] == "keep"
    assert len(api.writes) == 1
    # Repeating a release after the ownership migration makes no further patch.
    autoscaling.handoff(docs, autoscaling.targets(docs), read=api.read, write=api.write)
    assert len(api.writes) == 1


def test_first_creation_keeps_the_bootstrap_count():
    docs = resources()
    writes = []
    autoscaling.handoff(
        docs, autoscaling.targets(docs), read=lambda *_: None,
        write=lambda *args: writes.append(args),
    )
    assert docs[0]["spec"]["replicas"] == 2
    assert writes == []


def test_missing_bootstrap_count_uses_the_minimum_for_new_deployments():
    docs = resources()
    docs[0]["spec"].pop("replicas")
    autoscaling.handoff(
        docs, autoscaling.targets(docs), read=lambda *_: None,
        write=lambda *_: pytest.fail("new Deployment must not require handoff"),
    )
    assert docs[0]["spec"]["replicas"] == 2


def test_existing_deployment_without_apply_annotation_keeps_hpa_scale():
    docs = resources()
    api = Api(docs[0])
    api.current["metadata"].pop("annotations")
    autoscaling.handoff(docs, autoscaling.targets(docs), read=api.read, write=api.write)
    assert api.current["spec"]["replicas"] == 8
    assert "replicas" not in docs[0]["spec"]
    assert api.writes == []


@pytest.mark.parametrize("replacement", [False, True])
def test_concurrent_resize_or_replacement_prevents_baseline_rewrite(replacement):
    docs = resources()
    api = Api(docs[0])
    before = api.current["metadata"]["annotations"][autoscaling.LAST_APPLIED]
    api.resize_before_write = not replacement
    api.replace_before_write = replacement
    with pytest.raises(subprocess.CalledProcessError):
        autoscaling.handoff(docs, autoscaling.targets(docs), read=api.read, write=api.write)
    assert api.current["metadata"]["annotations"][autoscaling.LAST_APPLIED] == before
    assert api.current["spec"]["replicas"] == (8 if replacement else 9)
    assert docs[0]["spec"]["replicas"] == 2


@pytest.mark.parametrize("raw", ["broken json", "[]", "null", '{"spec":[]}'])
def test_invalid_baseline_is_not_replaced(raw):
    docs = resources()
    api = Api(docs[0])
    api.current["metadata"]["annotations"][autoscaling.LAST_APPLIED] = raw
    with pytest.raises(RuntimeError, match="last-applied"):
        autoscaling.handoff(docs, autoscaling.targets(docs), read=api.read, write=api.write)
    assert api.writes == []


@pytest.mark.parametrize("problem", ["deleting", "zero", "missing-uid", "missing-version"])
def test_unsafe_snapshot_stops_handoff(problem):
    docs = resources()
    api = Api(docs[0])
    if problem == "deleting":
        api.current["metadata"]["deletionTimestamp"] = "2026-12-11T00:00:00Z"
    elif problem == "zero":
        api.current["spec"]["replicas"] = 0
    else:
        api.current["metadata"].pop("uid" if problem == "missing-uid" else "resourceVersion")
    with pytest.raises(RuntimeError):
        autoscaling.handoff(docs, autoscaling.targets(docs), read=api.read, write=api.write)
    assert api.writes == []


def test_both_hpa_and_keda_cannot_own_one_deployment():
    docs = resources()
    docs.append(resources("ScaledObject")[1])
    with pytest.raises(ValueError, match="多个扩缩"):
        autoscaling.targets(docs)


def test_keda_can_adopt_only_the_explicitly_named_lkm_hpa():
    docs = resources("ScaledObject")
    desired = docs[1]
    desired["metadata"]["annotations"] = {"scaledobject.keda.sh/transfer-hpa-ownership": "true"}
    desired["spec"]["advanced"] = {"horizontalPodAutoscalerConfig": {"name": "backend"}}
    old = {"metadata": {"name": "backend", "labels": {"app.kubernetes.io/part-of": "lkm"}},
           "spec": {"scaleTargetRef": {"name": "backend"}}}
    autoscaling.check_live(docs, [old], [])
    old["metadata"]["name"] = "other"
    with pytest.raises(RuntimeError, match="双控制器"):
        autoscaling.check_live(docs, [old], [])


def test_plain_hpa_release_cannot_overwrite_a_keda_owned_target():
    docs = resources()
    old = {"metadata": {"name": "backend", "ownerReferences": [{
        "kind": "ScaledObject", "name": "backend", "uid": "owner", "controller": True,
    }]}, "spec": {"scaleTargetRef": {"name": "backend"}}}
    with pytest.raises(RuntimeError, match="所有者"):
        autoscaling.check_live(docs, [old], [])


def test_all_baselines_are_read_before_any_ownership_patch():
    first, second = resources(name="backend"), resources(name="auth")
    second[1]["metadata"]["name"] = "auth-scaler"
    docs = first + second
    apis = {name: Api(rows[0]) for name, rows in (("backend", first), ("auth", second))}
    apis["auth"].current["metadata"]["annotations"][autoscaling.LAST_APPLIED] = "broken"
    writes = []

    def read(kind, name):
        return apis[name].read(kind, name)

    with pytest.raises(RuntimeError, match="last-applied"):
        autoscaling.handoff(
            docs, autoscaling.targets(docs), read=read,
            write=lambda *args: writes.append(args),
        )
    assert writes == []
    assert docs[0]["spec"]["replicas"] == 2


@pytest.mark.parametrize("minimum,maximum", [(0, 10), (3, 2), (True, 10), (2, "10")])
def test_ha_scaling_bounds_are_nonzero_integers(minimum, maximum):
    docs = resources()
    docs[1]["spec"].update(minReplicas=minimum, maxReplicas=maximum)
    with pytest.raises(ValueError, match="副本区间"):
        autoscaling.targets(docs)


@pytest.mark.parametrize("problem", ["missing", "kind", "namespace", "disabled"])
def test_scalers_need_an_enabled_local_deployment(problem):
    docs = resources()
    if problem == "missing":
        docs[1]["spec"]["scaleTargetRef"]["name"] = "elsewhere"
    elif problem == "kind":
        docs[1]["spec"]["scaleTargetRef"]["kind"] = "StatefulSet"
    elif problem == "namespace":
        docs[1]["metadata"]["namespace"] = "other"
    else:
        docs[0]["spec"]["replicas"] = 0
    with pytest.raises(ValueError):
        autoscaling.targets(docs)
