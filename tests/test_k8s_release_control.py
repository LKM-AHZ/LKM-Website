"""Lock ownership must survive cleanup races and preserve original failures."""

import copy
import json
import subprocess
from unittest.mock import Mock

import pytest

from deploy.k8s import release_control as control


class Api:
    def __init__(self):
        self.resource = None
        self.calls = []
        self.fail_delete = False
        self.replace_on_delete = False

    def __call__(self, *args, data=None):
        self.calls.append((args, copy.deepcopy(data)))
        if args[0] == "create":
            if self.resource:
                raise subprocess.CalledProcessError(1, "create conflict")
            self.resource = copy.deepcopy(data)
            self.resource["metadata"].update(uid="uid-1", resourceVersion="1")
            return json.dumps(self.resource)
        if args[0] == "get":
            return json.dumps(self.resource) if self.resource else ""
        if args[0] == "patch":
            patch = json.loads(args[args.index("-p") + 1])
            assert patch["metadata"]["uid"] == self.resource["metadata"]["uid"]
            assert patch["metadata"]["resourceVersion"] == self.resource["metadata"]["resourceVersion"]
            self.resource["data"].update(patch["data"])
            self.resource["metadata"]["resourceVersion"] = "2"
            return ""
        if args[:2] == ("delete", "--raw"):
            if self.replace_on_delete:
                self.resource["metadata"].update(uid="new-owner-uid", resourceVersion="999")
                self.resource["data"]["owner"] = "other"
            if self.fail_delete or data["preconditions"] != {
                "uid": self.resource["metadata"]["uid"],
                "resourceVersion": self.resource["metadata"]["resourceVersion"],
            }:
                raise subprocess.CalledProcessError(1, "delete conflict")
            self.resource = None
            return ""
        return ""


def test_lock_records_owner_stage_and_uses_conditional_delete():
    api = Api()
    with control.hold(api, "prod") as session:
        assert api.resource["data"]["owner"] == session.owner
        assert api.resource["data"]["overlay"] == "prod"
        session.phase("migration:migrate-auth")
        assert api.resource["data"]["phase"] == "migration:migrate-auth"
    assert api.resource is None and control.CURRENT.get() is None
    args, options = next(c for c in api.calls if c[0][:2] == ("delete", "--raw"))
    assert args[2].endswith("/configmaps/lkm-release-lock")
    assert options["preconditions"] == {"uid": "uid-1", "resourceVersion": "2"}


def test_replaced_lock_rejects_writes_and_never_deletes_new_owner(capsys):
    api = Api()
    with pytest.raises(RuntimeError, match="所有权"):
        with control.hold(api, "prod") as session:
            api.resource["data"]["owner"] = "other"
            session.write("apply", "-f", "-", data={"items": []})
    assert api.resource["data"]["owner"] == "other"
    assert not any(args[0] in {"apply", "delete"} for args, _ in api.calls)
    assert control.CURRENT.get() is None
    assert "保留原始错误" in capsys.readouterr().err


def test_delete_precondition_handles_replacement_after_ownership_read():
    api = Api()
    session = control.Session(api, "prod")
    session.acquire()
    api.replace_on_delete = True
    with pytest.raises(subprocess.CalledProcessError):
        session.release()
    assert api.resource["metadata"]["uid"] == "new-owner-uid"


def test_cleanup_failure_does_not_mask_migration_error(capsys):
    api = Api()
    api.fail_delete = True
    with pytest.raises(ValueError, match="migration failed"):
        with control.hold(api, "prod"):
            raise ValueError("migration failed")
    assert api.resource is not None and control.CURRENT.get() is None
    assert "保留原始错误" in capsys.readouterr().err


def test_cleanup_failure_after_success_is_reported():
    api = Api()
    api.fail_delete = True
    with pytest.raises(RuntimeError, match="锁清理失败"):
        with control.hold(api, "prod"):
            pass


def test_failed_acquisition_cannot_release_preexisting_lock():
    api = Api()
    api.resource = {"metadata": {"uid": "other"}, "data": {"owner": "other"}}
    with pytest.raises(subprocess.CalledProcessError):
        with control.hold(api, "prod"):
            pytest.fail("cannot enter an owned release")
    assert len(api.calls) == 1 and api.resource["metadata"]["uid"] == "other"


def test_interruption_releases_own_lock_and_restores_context():
    api = Api()
    with pytest.raises(KeyboardInterrupt):
        with control.hold(api, "prod"):
            raise KeyboardInterrupt
    assert api.resource is None and control.CURRENT.get() is None


def test_cluster_mutation_requires_active_release():
    with pytest.raises(RuntimeError, match="未持有发布锁"):
        control.require()


def test_job_conditional_delete_targets_batch_api_and_waits_for_dependents():
    command = Mock()
    control.delete_uid(command, "jobs", "migrate-auth", "previous-job")
    assert command.call_args.args[2] == "/apis/batch/v1/namespaces/lkm/jobs/migrate-auth"
    assert command.call_args.kwargs["data"]["preconditions"] == {"uid": "previous-job"}
    assert command.call_args.kwargs["data"]["propagationPolicy"] == "Foreground"
