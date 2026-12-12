"""Missing scrape/rate samples must never become a synthetic zero-load success."""

import pytest

from deploy.k8s import rps_readiness as rps


def endpoints(*addresses):
    return {"subsets": [{"ports": [{"port": 9100}],
                         "addresses": [{"ip": ip} for ip in addresses]}]}


def test_query_is_scoped_to_all_current_ready_pod_addresses():
    query = rps.coverage_query("backend", {"spec": {"replicas": 2}},
                               endpoints("10.0.0.1", "10.0.0.2"))
    assert 'job="lkm-backend"' in query
    assert 'service="backend"' in query
    assert "instance=~" in query and "9100" in query
    assert "count(up" in query and "count(rate(" in query
    assert query.count("== 2") == 2
    assert "or vector(0)" not in query


def test_missing_or_extra_endpoints_wait_for_the_rollout_to_settle():
    for data in (None, endpoints("10.0.0.1"), endpoints("10.0.0.1", "10.0.0.2", "10.0.0.3")):
        assert rps.coverage_query("auth", {"spec": {"replicas": 2}}, data) is None
    assert rps.coverage_query("auth", {"spec": {"replicas": 0}}, endpoints()) is None


@pytest.mark.parametrize("value", ["NaN", "+Inf", "0", "-1", "invalid"])
def test_nonpositive_or_invalid_coverage_is_not_ready(value):
    assert not rps.covered({"status": "success", "data": {
        "resultType": "vector", "result": [{"value": [1, value]}],
    }})


def test_success_requires_a_single_valid_coverage_result():
    assert rps.covered({"status": "success", "data": {
        "resultType": "vector", "result": [{"value": [1, "3"]}],
    }})
    for response in ({}, [], {"status": "error"}, {"status": "success", "data": []},
                     {"status": "success", "data": {"resultType": "vector", "result": []}}):
        assert not rps.covered(response)
