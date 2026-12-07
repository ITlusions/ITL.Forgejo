"""Access failures: no reliable log source exists, so everything is truthfully empty (see the service docstring)."""

import pytest

from base.services import access_failures, nav_counts

EMAIL = "manager@example.test"
HEADERS = {"X-Auth-Request-Email": EMAIL}


@pytest.fixture()
def client(monkeypatch):
    import base.portal
    from base.app import create_app
    monkeypatch.setattr(base.portal, "read_managers", lambda: [EMAIL])
    return create_app(validate=False).test_client()


def test_no_source_means_no_failures_and_no_results():
    assert access_failures.list_failures() == []
    assert access_failures.list_failures(hours=1, integration="x") == []
    assert access_failures.last_result("x", "docker push") is None


def test_badge_is_absent_not_zero():
    nav_counts.reset()
    nav_counts.register_provider("access_failures", access_failures.nav_count)
    assert nav_counts.count_for("access_failures") is None


def test_page_explains_what_is_missing(client):
    body = client.get("/manage/access-failures", headers=HEADERS).get_data(as_text=True)
    assert "No access-failure data source" in body
    assert "Traefik access log" in body and "ACCESS_LOG_TEMPLATE" in body
    assert "<table" not in body


def test_page_renders_rows_when_a_source_reports_failures(client, monkeypatch):
    row = {"when": "2026-12-07T01:02:03Z", "integration": "demo", "operation": "docker push", "run": "", "error": "denied"}
    monkeypatch.setattr(access_failures, "list_failures", lambda hours=24, integration=None: [row])
    body = client.get("/manage/access-failures", headers=HEADERS).get_data(as_text=True)
    assert "docker push" in body and "denied" in body and "2026-12-07T01:02:03Z" in body
    assert "No access-failure data source" not in body