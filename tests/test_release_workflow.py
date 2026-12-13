"""Keep production behind paired-source gates and the migration-aware publisher."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def test_root_release_requires_source_and_contract_gates_before_publication():
    workflow = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())
    release = workflow["jobs"]["release"]
    assert set(release["needs"]) == {
        "contracts", "source-gates", "auth-source-gates", "bot-source-gates",
    }
    assert release["environment"] == "production"
    assert workflow["concurrency"]["cancel-in-progress"] is False
    steps = release["steps"]
    builds = {step["id"]: step["with"] for step in steps
              if "docker/build-push-action@" in step.get("uses", "")}
    assert set(builds) == {"service", "auth", "bot"}
    assert builds["service"]["context"] == "LKM-service"
    assert builds["auth"]["context"] == "LKM-auth"
    assert builds["bot"]["context"] == "LKM-bot"
    commands = "\n".join(step.get("run", "") for step in steps)
    assert "$SERVICE_IMAGE@$SERVICE_DIGEST" in commands
    assert "$AUTH_IMAGE@$AUTH_DIGEST" in commands
    assert '"$OVERLAY" --bundle "$RUNNER_TEMP/release-bundle.json" --apply' in commands
    assert "set image" not in commands


def test_service_ci_no_longer_publishes_or_updates_production():
    workflow = yaml.safe_load((ROOT / "LKM-service/.github/workflows/ci.yml").read_text())
    assert "deploy" not in workflow["jobs"]
    for job in workflow["jobs"].values():
        for step in job.get("steps", []):
            assert "set image" not in step.get("run", "")
            if "docker/build-push-action@" in step.get("uses", ""):
                assert step["with"]["push"] is False
