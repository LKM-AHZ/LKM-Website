"""A release pins both images, both gitlinks, and the root configuration."""

import copy
import json

import pytest

from deploy.k8s import release_bundle as bundles


def bundle():
    return {"schema_version": 1, "root_commit": "a" * 40,
            "service_commit": "b" * 40, "auth_commit": "c" * 40,
            "overlay": "rabbitmq", "images": {
                "service": "registry/service@sha256:" + "d" * 64,
                "auth": "registry/auth@sha256:" + "e" * 64,
            }}


@pytest.mark.parametrize("value", ["registry/service:latest", "registry/service:v1", "x@sha256:abc"])
def test_tags_and_incomplete_digests_cannot_define_a_release(value):
    current = bundle()
    current["images"]["service"] = value
    with pytest.raises(ValueError, match="immutable"):
        bundles.validate(current)


def test_source_and_overlay_must_match_the_checked_out_release(tmp_path, monkeypatch):
    current = bundle()
    path = tmp_path / "release.json"
    path.write_text(json.dumps(current))
    actual = {field: current[field] for field in ("root_commit", "service_commit", "auth_commit")}
    monkeypatch.setattr(bundles, "source", lambda _repo: actual)
    assert bundles.load(path, repo=tmp_path, overlay="rabbitmq") == current
    with pytest.raises(ValueError, match="overlay"):
        bundles.load(path, repo=tmp_path, overlay="prod")
    actual["auth_commit"] = "f" * 40
    with pytest.raises(ValueError, match="source"):
        bundles.load(path, repo=tmp_path, overlay="rabbitmq")


def test_pin_images_updates_migrations_runtime_and_init_without_touching_sidecars():
    def job(name, image):
        return {"kind": "Job", "metadata": {"name": name}, "spec": {"template": {
            "spec": {"containers": [{"image": image}]},
        }}}
    docs = [job("migrate-biz", "lkm-service:latest"), job("migrate-auth", "lkm-auth:latest")]
    runtime = copy.deepcopy(docs[0])
    runtime.update(kind="Deployment", metadata={"name": "worker"})
    pod = runtime["spec"]["template"]["spec"]
    pod["containers"].append({"image": "other:stable"})
    pod["initContainers"] = [{"image": "lkm-auth:latest"}]
    docs.append(runtime)
    current = bundle()
    bundles.pin_images(docs, current)
    assert docs[0]["spec"]["template"]["spec"]["containers"][0]["image"] == current["images"]["service"]
    assert pod["initContainers"][0]["image"] == current["images"]["auth"]
    assert pod["containers"][1]["image"] == "other:stable"


def test_source_refuses_checkout_drift_and_dirty_build_context(tmp_path, monkeypatch):
    def git(repo, *args):
        if args[0] == "status":
            return " M app/config.py" if repo.name == "LKM-service" else ""
        if args[0] == "ls-tree":
            return "160000 commit " + "b" * 40 + "\tLKM-service"
        return "b" * 40 if repo.name == "LKM-service" else "a" * 40
    monkeypatch.setattr(bundles, "git", git)
    with pytest.raises(ValueError, match="uncommitted"):
        bundles.source(tmp_path)
