"""Readiness requires the desired Pod revision, not an old green condition."""

import copy
from unittest.mock import patch

import pytest

from deploy.k8s import readiness, release


def workload(kind="Deployment", replicas=3):
    desired = {
        "kind": kind, "metadata": {"name": "example"},
        "spec": {"replicas": replicas, "template": {"metadata": {}, "spec": {
            "containers": [{"name": "app", "image": "app:v2"}],
        }}},
    }
    target, = readiness.prepare([desired])
    live = copy.deepcopy(desired)
    live["metadata"]["generation"] = 2
    live["status"] = {
        "observedGeneration": 2, "replicas": replicas, "updatedReplicas": replicas,
        "readyReplicas": replicas, "availableReplicas": replicas,
    }
    return desired, target, live


@pytest.mark.parametrize("field,value", [
    ("observedGeneration", 1), ("updatedReplicas", 2),
    ("availableReplicas", 2), ("replicas", 4),
    ("terminatingReplicas", 1),
])
def test_previous_or_incomplete_rollout_is_not_ready(field, value):
    _, target, live = workload()
    live["status"][field] = value
    assert not readiness.ready(live, target)


def test_old_operator_pods_cannot_pass_the_new_revision_barrier():
    _, target, live = workload("StatefulSet")
    live["spec"]["template"]["metadata"]["annotations"][readiness.REVISION] = "old"
    assert not readiness.ready(live, target)
    assert not readiness.ready(None, target)


def test_fixed_name_configmap_rolls_consumers_without_changing_image():
    desired, _, live = workload()
    desired["spec"]["template"]["spec"]["containers"][0]["envFrom"] = [
        {"configMapRef": {"name": "app-config"}},
    ]
    config = {"kind": "ConfigMap", "metadata": {"name": "app-config"},
              "data": {"LKM_WORKER_SHUTDOWN_TIMEOUT_S": "120"}}
    first, = readiness.prepare([desired], configuration=[config])
    live = copy.deepcopy(desired)
    live["metadata"]["generation"] = 2
    live["status"] = {
        "observedGeneration": 2, "replicas": 3, "updatedReplicas": 3,
        "readyReplicas": 3, "availableReplicas": 3,
    }
    assert readiness.ready(live, first)
    config["data"]["LKM_WORKER_SHUTDOWN_TIMEOUT_S"] = "90"
    changed, = readiness.prepare([desired], configuration=[config])
    assert changed.revision != first.revision
    assert not readiness.ready(live, changed)
    assert readiness.prepare([desired], configuration=[config]) == [changed]


def test_config_metadata_and_unrelated_maps_do_not_force_rollouts():
    desired, _, _ = workload()
    desired["spec"]["template"]["spec"]["containers"][0]["envFrom"] = [
        {"configMapRef": {"name": "used"}},
    ]
    used = {"kind": "ConfigMap", "metadata": {"name": "used"},
            "data": {"a": "1", "b": "2"}}
    unrelated = {"kind": "ConfigMap", "metadata": {"name": "other"},
                 "data": {"c": "3"}}
    first = readiness.prepare([desired], configuration=[used, unrelated])
    used["metadata"].update(resourceVersion="23", annotations={"note": "changed"})
    used["data"] = {"b": "2", "a": "1"}
    unrelated["data"]["c"] = "4"
    assert readiness.prepare([desired], configuration=[unrelated, used]) == first


@pytest.mark.parametrize("spec", [
    {"initContainers": [{"env": [{"valueFrom": {"configMapKeyRef": {
        "name": "used", "key": "value",
    }}}]}]},
    {"volumes": [{"configMap": {"name": "used"}}]},
    {"volumes": [{"projected": {"sources": [{"configMap": {"name": "used"}}]}}]},
])
def test_init_and_projected_configmaps_participate_in_revision(spec):
    desired, _, _ = workload()
    desired["spec"]["template"]["spec"].update(spec)
    config = {"kind": "ConfigMap", "metadata": {"name": "used"},
              "binaryData": {"value": "YQ=="}}
    first = readiness.prepare([desired], configuration=[config])
    config["binaryData"]["value"] = "Yg=="
    assert readiness.prepare([desired], configuration=[config]) != first


def test_same_name_map_in_another_namespace_does_not_change_pods():
    desired, _, _ = workload()
    desired["spec"]["template"]["spec"]["volumes"] = [
        {"configMap": {"name": "used"}},
    ]
    external = {"kind": "ConfigMap", "metadata": {"name": "used", "namespace": "other"},
                "data": {"a": "1"}}
    assert readiness.prepare([desired], configuration=[external]) == (
        readiness.prepare([desired])
    )


def test_on_delete_statefulset_needs_updated_replicas():
    _, target, live = workload("StatefulSet")
    live["spec"]["updateStrategy"] = {"type": "OnDelete"}
    live["status"]["updatedReplicas"] = 0
    assert not readiness.ready(live, target)


def test_autoscaling_accepts_current_healthy_scale_but_not_zero():
    desired, _, live = workload()
    scaler = {"kind": "HorizontalPodAutoscaler", "metadata": {"name": "example"},
              "spec": {"scaleTargetRef": {"name": "example"}}}
    target, = readiness.prepare([desired, scaler])
    live["spec"]["replicas"] = 2
    for key in ("replicas", "updatedReplicas", "readyReplicas", "availableReplicas"):
        live["status"][key] = 2
    assert readiness.ready(live, target)
    live["spec"]["replicas"] = 0
    assert not readiness.ready(live, target)


def test_disabled_workload_waits_until_previous_pods_are_gone():
    _, target, live = workload(replicas=0)
    assert readiness.ready(live, target)
    live["status"]["replicas"] = 1
    assert not readiness.ready(live, target)


def test_failed_current_rollout_stops_waiting():
    _, target, live = workload()
    live["status"]["conditions"] = [{
        "type": "Progressing", "status": "False", "reason": "ProgressDeadlineExceeded",
    }]
    with pytest.raises(RuntimeError, match="example"):
        readiness.ready(live, target)


@pytest.mark.parametrize("kind,spec", [
    ("RedisFailover", {"redis": {"replicas": 2}, "sentinel": {"replicas": 3}}),
    ("RabbitmqCluster", {"replicas": 3}),
])
def test_operator_markers_are_stable_until_configuration_changes(kind, spec):
    resource = {"kind": kind, "metadata": {"name": "cluster"}, "spec": spec}
    first = readiness.prepare([resource])
    assert readiness.prepare([resource]) == first
    if kind == "RedisFailover":
        resource["spec"]["redis"]["customConfig"] = ["maxmemory 256mb"]
        changed = readiness.prepare([resource])
        assert changed[0].revision != first[0].revision
        assert changed[1].revision == first[1].revision
    else:
        resource["spec"]["rabbitmq"] = {"additionalConfig": "default_queue_type = quorum"}
        assert readiness.prepare([resource])[0].revision != first[0].revision


def test_certificate_requires_ready_for_current_generation():
    certificate = {"metadata": {"generation": 2}, "status": {"conditions": [{
        "type": "Ready", "status": "True", "observedGeneration": 1,
    }]}}
    assert not readiness.certificate_ready(certificate)
    certificate["status"]["conditions"][0]["observedGeneration"] = 2
    assert readiness.certificate_ready(certificate)


def test_wait_handles_not_created_and_old_observation_then_converges():
    _, target, live = workload()
    old = copy.deepcopy(live)
    old["status"]["observedGeneration"] = 1
    with (
        patch.object(release, "read_resource", side_effect=[None, old, live]) as read,
        patch.object(release.time, "monotonic", side_effect=[0, 0, 3, 6]),
        patch.object(release.time, "sleep") as sleep,
    ):
        release.wait_workloads([target], timeout=30)
    assert read.call_count == 3 and sleep.call_count == 2


def test_wait_timeout_identifies_unready_resource():
    _, target, _ = workload()
    with (
        patch.object(release.time, "monotonic", side_effect=[0, 31]),
        pytest.raises(RuntimeError, match="deployment/example"),
    ):
        release.wait_workloads([target], timeout=30)
