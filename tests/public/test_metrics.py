"""/metrics: Prometheus text format, bounded labels, and no false "empty cluster" when the API cannot be read."""

import pytest

from base.app import create_app
from base.services import kube, metrics


class FakeKube:
    def __init__(self, crs=None, jobs=None, fail=False):
        self.crs, self.jobs, self.fail = crs or [], jobs or [], fail

    def list_custom_objects(self, *_args):
        if self.fail:
            raise RuntimeError("apiserver down")
        return self.crs

    def list_jobs(self, *_args):
        if self.fail:
            raise RuntimeError("apiserver down")
        return self.jobs


def cr(phase):
    return {"status": {"phase": phase}}


def job(start, end="", succeeded=0, failed=0):
    return {"status": {"startTime": start, "completionTime": end, "succeeded": succeeded, "failed": failed}}


@pytest.fixture
def client(monkeypatch):
    metrics.reset()
    monkeypatch.setattr(kube, "get_kube", lambda: FakeKube(
        crs=[cr("Ready"), cr("Ready"), cr("Failed")],
        jobs=[job("2026-12-06T10:00:00Z", "2026-12-06T10:00:30Z", succeeded=1), job("2026-12-06T11:00:00Z", failed=1),
              job("2026-12-06T12:00:00Z")]))
    from base.services import credentials, managers
    monkeypatch.setattr(credentials, "github_app_configured", lambda: True)
    monkeypatch.setattr(managers, "read_managers", lambda: ["a@example.test", "team:x"])
    return create_app(validate=False).test_client()


def sample(text, name, **labels):
    wanted = "".join(f'{k}="{v}"' for k, v in labels.items())
    for line in text.splitlines():
        if line.startswith(name) and not line.startswith("#"):
            head, _, value = line.rpartition(" ")
            if head == name + ("{" + ",".join(f'{k}="{v}"' for k, v in labels.items()) + "}" if labels else "") or (wanted and wanted in head.replace(",", "")):
                return float(value)
    return None


def test_content_type_and_headers(client):
    response = client.get("/metrics")
    assert response.status_code == 200
    assert response.headers["Content-Type"] == "text/plain; version=0.0.4; charset=utf-8"


def test_state_gauges(client):
    text = client.get("/metrics").get_data(as_text=True)
    assert sample(text, "ci_portal_ciintegrations", phase="Ready") == 2
    assert sample(text, "ci_portal_ciintegrations", phase="Failed") == 1
    assert sample(text, "ci_portal_ciintegrations", phase="Pending") == 0
    assert sample(text, "ci_portal_reconciler_jobs", outcome="succeeded") == 1
    assert sample(text, "ci_portal_reconciler_jobs", outcome="failed") == 1
    assert sample(text, "ci_portal_reconciler_jobs", outcome="running") == 1
    assert sample(text, "ci_portal_source_up", source="kubernetes") == 1
    assert sample(text, "ci_portal_github_app_configured") == 1
    assert sample(text, "ci_portal_managers") == 2
    assert sample(text, "ci_portal_reconciler_last_run_timestamp_seconds") == 1796558400  # 2026-12-06T12:00:00Z


def test_unreadable_cluster_is_reported_as_down_not_empty(monkeypatch, client):
    metrics.reset()
    monkeypatch.setattr(kube, "get_kube", lambda: FakeKube(fail=True))
    text = client.get("/metrics").get_data(as_text=True)
    assert sample(text, "ci_portal_source_up", source="kubernetes") == 0
    assert "ci_portal_ciintegrations" not in text


def test_request_counters_use_the_route_not_the_path(client):
    client.get("/healthz")
    client.get("/this/does/not/exist/1")
    client.get("/this/does/not/exist/2")
    text = client.get("/metrics").get_data(as_text=True)
    assert 'ci_portal_http_requests_total{method="GET",route="/healthz",status="200"} 1' in text
    assert 'ci_portal_http_requests_total{method="GET",route="unmatched",status="404"} 2' in text
    assert "this/does/not" not in text
    assert 'ci_portal_http_request_duration_seconds_count{method="GET",route="/healthz"} 1' in text
    assert 'ci_portal_http_request_duration_seconds_bucket{method="GET",route="/healthz",le="+Inf"} 1' in text


def test_histogram_buckets_are_cumulative(client):
    metrics.observe_request("GET", "/x", 200, 0.03)
    text = metrics.render()
    assert 'route="/x",le="0.025"} 0' in text
    assert 'route="/x",le="0.05"} 1' in text
    assert 'route="/x",le="10.0"} 1' in text


def test_state_read_is_cached_between_scrapes(monkeypatch, client):
    calls = []
    real = kube.get_kube
    monkeypatch.setattr(kube, "get_kube", lambda: calls.append(1) or real())
    client.get("/metrics")
    client.get("/metrics")
    assert len(calls) == 1


def test_label_values_are_escaped():
    assert metrics._labels(route='a"b\\c\nd') == '{route="a\\"b\\\\c\\nd"}'


def test_build_info_and_event_counter(client):
    metrics.count_event("webhook_failed")
    text = client.get("/metrics").get_data(as_text=True)
    assert 'ci_portal_build_info{version="dev",revision="unknown"} 1' in text
    assert 'ci_portal_events_total{event="webhook_failed"} 1' in text
