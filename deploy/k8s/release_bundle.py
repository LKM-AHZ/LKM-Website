"""Bind application image digests to one root/submodule source revision."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
from pathlib import Path

OVERLAYS = ("prod", "rabbitmq", "rabbitmq-tls", "chat-migration", "chat-cutover")
FIELDS = {"schema_version", "root_commit", "service_commit", "auth_commit", "overlay", "images"}
COMMIT = re.compile(r"[0-9a-f]{40}")
IMAGE = re.compile(r"[a-z0-9][a-z0-9._:/-]*@sha256:[0-9a-f]{64}")


def validate(bundle: dict) -> dict:
    expected = FIELDS | {"bot_commit"} if isinstance(bundle, dict) and bundle.get("schema_version") == 2 else FIELDS
    if not isinstance(bundle, dict) or set(bundle) != expected:
        raise ValueError("release bundle has unexpected fields")
    if type(bundle["schema_version"]) is not int or bundle["schema_version"] not in {1, 2}:
        raise ValueError("unsupported release bundle version")
    for field in ("root_commit", "service_commit", "auth_commit", *(("bot_commit",) if bundle["schema_version"] == 2 else ())):
        if not isinstance(bundle[field], str) or not COMMIT.fullmatch(bundle[field]):
            raise ValueError(f"invalid {field}")
    if bundle["overlay"] not in OVERLAYS:
        raise ValueError("release bundle requires a production overlay")
    images = bundle["images"]
    components = {"service", "auth", "bot"} if bundle["schema_version"] == 2 else {"service", "auth"}
    if not isinstance(images, dict) or set(images) != components:
        raise ValueError("release bundle requires all application images")
    for name, ref in images.items():
        if not isinstance(ref, str) or not IMAGE.fullmatch(ref):
            raise ValueError(f"{name} image must use an immutable sha256 digest")
    if len(set(images.values())) != len(images):
        raise ValueError("service and auth must use independent images")
    return bundle


def git(repo: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


def source(repo: Path, *, include_bot: bool = False) -> dict[str, str]:
    if git(repo, "status", "--porcelain", "--untracked-files=normal", "--ignore-submodules=all"):
        raise ValueError("release root has uncommitted source changes")
    revisions = {"root_commit": git(repo, "rev-parse", "HEAD")}
    modules = [("service", "LKM-service"), ("auth", "LKM-auth")]
    if include_bot:
        modules.append(("bot", "LKM-bot"))
    for name, path in modules:
        entry = git(repo, "ls-tree", "HEAD", "--", path).split()
        if len(entry) != 4 or entry[:2] != ["160000", "commit"]:
            raise ValueError(f"{path} must be a pinned submodule")
        checkout = repo / path
        if git(checkout, "rev-parse", "HEAD") != entry[2]:
            raise ValueError(f"{path} checkout differs from the root gitlink")
        if git(checkout, "status", "--porcelain", "--untracked-files=normal"):
            raise ValueError(f"{path} has uncommitted source changes")
        revisions[name + "_commit"] = entry[2]
    return revisions


def load(path: Path, *, repo: Path, overlay: str) -> dict:
    bundle = validate(json.loads(path.read_text(encoding="utf-8")))
    if bundle["overlay"] != overlay:
        raise ValueError("release bundle overlay does not match the requested target")
    actual = source(repo, include_bot=True) if bundle["schema_version"] == 2 else source(repo)
    if any(bundle[field] != value for field, value in actual.items()):
        raise ValueError("release bundle source does not match this checkout")
    return bundle


def pin_images(resources: list[dict], bundle: dict) -> None:
    validate(bundle)
    jobs = {r["metadata"]["name"]: r for r in resources if r["kind"] == "Job"}
    mapping = {}
    components = [("migrate-biz", "service"), ("migrate-auth", "auth")]
    if "migrate-bot" in jobs:
        if "bot" not in bundle["images"]:
            raise ValueError("Bot deployments require a version 2 three-image release bundle")
        components.append(("migrate-bot", "bot"))
    elif any(item["kind"] == "Deployment" and item["metadata"]["name"] == "lkmbot" and item.get("spec", {}).get("replicas", 1) > 0 for item in resources):
        raise ValueError("Bot deployments require the migrate-bot Job")
    for job, component in components:
        if job not in jobs:
            raise ValueError("release bundle requires both migration Jobs")
        original = jobs[job]["spec"]["template"]["spec"]["containers"][0]["image"]
        if original in mapping:
            raise ValueError("migration chains must declare separate image references")
        mapping[original] = bundle["images"][component]
    for resource in resources:
        spec = resource.get("spec", {})
        template = spec.get("template", {})
        if resource["kind"] == "CronJob":
            template = spec.get("jobTemplate", {}).get("spec", {}).get("template", {})
        pod = template.get("spec", {})
        for container in (*pod.get("containers", []), *pod.get("initContainers", [])):
            if container.get("image") in mapping:
                container["image"] = mapping[container["image"]]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--overlay", choices=OVERLAYS, required=True)
    parser.add_argument("--service-image", required=True)
    parser.add_argument("--auth-image", required=True)
    parser.add_argument("--bot-image", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    bundle = validate({
        "schema_version": 2, **source(args.repo, include_bot=True), "overlay": args.overlay,
        "images": {"service": args.service_image, "auth": args.auth_image, "bot": args.bot_image},
    })
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(bundle, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
