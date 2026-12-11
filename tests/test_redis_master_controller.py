"""Offline regressions for Redis discovery and stable endpoint convergence."""

import importlib.util
from pathlib import Path
from unittest.mock import MagicMock
from urllib.error import HTTPError

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def controller(monkeypatch, tmp_path):
    path = ROOT / "deploy/k8s/redis-master-controller/controller.py"
    spec = importlib.util.spec_from_file_location("redis_master_controller", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "_READY", tmp_path / "ready")
    monkeypatch.setattr(module, "_HEARTBEAT", tmp_path / "alive")
    monkeypatch.setattr(module, "_MAX_STALE", 15)
    return module


@pytest.mark.parametrize("value", [
    ("127.0.0.1", 6379), ("0.0.0.0", 6379), ("169.254.1.2", 6379),
    ("224.0.0.1", 6379), ("redis.example", 6379), ("10.0.0.1", 0),
    ("10.0.0.1", 65536), ("10.0.0.1", True), ("::1", 6379),
    b"\xff:6379", None, ("10.0.0.1", 6379, "extra"),
])
def test_invalid_master_never_becomes_an_endpoint(controller, value):
    assert controller.parse_master_addr(value) is None


def test_ipv6_master_can_be_published(controller):
    assert controller.parse_master_addr("[fd00::9]:6379") == ("fd00::9", 6379)
    body = controller.build_endpoints("fd00::9", 6379)
    assert body["subsets"][0]["addresses"] == [{"ip": "fd00::9"}]


@pytest.mark.parametrize("role", [b"master", b"slave"])
def test_discovery_verifies_role_and_closes_clients(controller, monkeypatch, role):
    sentinel = MagicMock()
    sentinel.discover_master.return_value = ("10.0.0.9", 6379)
    observer = MagicMock()
    sentinel.sentinels = [observer]
    factory = MagicMock(return_value=sentinel)
    monkeypatch.setattr(controller.redis.sentinel, "Sentinel", factory)
    primary = MagicMock()
    primary.__enter__.return_value.role.return_value = [role, 0, []]
    connect = MagicMock(return_value=primary)
    monkeypatch.setattr(controller.redis, "Redis", connect)
    if role == b"master":
        assert controller.current_master() == ("10.0.0.9", 6379)
    else:
        with pytest.raises(RuntimeError, match="no longer"):
            controller.current_master()
    assert factory.call_args.kwargs["min_other_sentinels"] == 1
    assert connect.call_args.kwargs["host"] == "10.0.0.9"
    observer.close.assert_called_once()
    primary.__exit__.assert_called_once()


def test_failover_updates_only_address_with_resource_version(controller, monkeypatch):
    old = controller.build_endpoints("10.0.0.8", 6379)
    old["metadata"]["resourceVersion"] = "42"
    request = MagicMock(side_effect=[old, {}])
    monkeypatch.setattr(controller, "_request", request)
    monkeypatch.setattr(controller, "current_master", lambda: ("10.0.0.9", 6380))
    controller.sync_once()
    method, path, body = request.call_args.args
    assert method == "PATCH"
    assert path.endswith("/endpoints/redis")
    assert body["metadata"] == {"resourceVersion": "42"}
    assert body["subsets"][0]["addresses"] == [{"ip": "10.0.0.9"}]
    assert body["subsets"][0]["ports"][0]["port"] == 6380


def test_unchanged_endpoint_is_not_written_again(controller, monkeypatch):
    body = controller.build_endpoints("10.0.0.9", 6379)
    request = MagicMock(return_value=body)
    monkeypatch.setattr(controller, "_request", request)
    controller.publish(body["subsets"])
    request.assert_called_once()
    assert request.call_args.args[0] == "GET"


@pytest.mark.parametrize("status", [404, 409])
def test_missing_or_changed_resource_is_not_overwritten(controller, monkeypatch, status):
    old = {"metadata": {"resourceVersion": "42"}, "subsets": []}
    failure = HTTPError("https://cluster", status, "rejected", {}, None)
    responses = [failure] if status == 404 else [old, failure]
    request = MagicMock(side_effect=responses)
    monkeypatch.setattr(controller, "_request", request)
    with pytest.raises(HTTPError):
        controller.publish(controller.build_endpoints("10.0.0.9", 6379)["subsets"])
    assert "POST" not in [c.args[0] for c in request.call_args_list]


def test_failure_withdraws_expired_endpoint_then_recovers(controller, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(controller.time, "monotonic", lambda: now[0])
    sync = MagicMock(side_effect=[None, RuntimeError(), RuntimeError(), None])
    publish = MagicMock()
    monkeypatch.setattr(controller, "sync_once", sync)
    monkeypatch.setattr(controller, "publish", publish)
    loop = controller.Controller()
    loop.step()
    assert controller.healthy(controller._READY, 30)
    now[0] = 105.0
    loop.step()
    assert not controller._READY.exists()
    assert controller.healthy(controller._HEARTBEAT, 60)
    publish.assert_not_called()
    now[0] = 115.0
    loop.step()
    publish.assert_called_once_with([])
    now[0] = 120.0
    loop.step()
    assert controller.healthy(controller._READY, 30)
    assert loop.last_success == 120.0


def test_startup_failure_withdraws_address_from_previous_process(controller, monkeypatch):
    monkeypatch.setattr(controller, "sync_once", MagicMock(side_effect=RuntimeError()))
    publish = MagicMock()
    monkeypatch.setattr(controller, "publish", publish)
    controller.Controller().step()
    publish.assert_called_once_with([])
    assert not controller._READY.exists()


def test_api_outage_keeps_readiness_false_and_heartbeat_alive(controller, monkeypatch):
    monkeypatch.setattr(controller, "sync_once", MagicMock(side_effect=RuntimeError()))
    monkeypatch.setattr(controller, "publish", MagicMock(side_effect=OSError()))
    controller.Controller().step()
    assert not controller._READY.exists()
    assert controller.healthy(controller._HEARTBEAT, 60)


def test_health_expires_and_rejects_corrupt_state(controller, monkeypatch):
    monkeypatch.setattr(controller.time, "monotonic", lambda: 100.0)
    controller.touch(controller._READY)
    monkeypatch.setattr(controller.time, "monotonic", lambda: 131.0)
    assert not controller.healthy(controller._READY, 30)
    controller._READY.write_text("invalid")
    assert not controller.healthy(controller._READY, 30)
