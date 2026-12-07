"""Pipelines pages with seeded scan data: list tabs, filters, detail pages, scan trigger, access."""

import time

import pytest

from base.services.pipeline_parsers import parse_workflow
from base.services.pipelines import build_pipeline_data

EMAIL = "manager@example.test"
HEADERS = {"X-Auth-Request-Email": EMAIL}
SHA = "b" * 40

CALLER = (f"name: CI\non: [push]\njobs:\n  build:\n    uses: ITlusions/ci/.github/workflows/build.yml@v1\n"
          f"  test:\n    runs-on: x\n    steps:\n      - uses: actions/checkout@v3\n      - uses: actions/cache@main\n"
          f"      - uses: actions/setup-python@{SHA}\n")
REUSABLE = "name: Build\non:\n  workflow_call:\njobs:\n  b:\n    runs-on: x\n    steps:\n      - run: ls\n"


def scan_data():
    repos = [
        {"repo": "ITlusions/app", "workflows": [parse_workflow(CALLER, ".github/workflows/ci.yml")], "actions": []},
        {"repo": "ITlusions/ci", "workflows": [parse_workflow(REUSABLE, ".github/workflows/build.yml")], "actions": []},
        {"repo": "ITlusions/empty", "workflows": [], "actions": []},
    ]
    info = {"ITlusions/ci": {"latest": "v1.2.0", "sha_to_tag": {}, "tags": ["v1.2.0", "v1.0.0"]},
            "actions/checkout": {"latest": "v4.2.2", "sha_to_tag": {}, "tags": ["v4.2.2"]},
            "actions/cache": {"latest": "v4.0.0", "sha_to_tag": {}, "tags": ["v4.0.0"]},
            "actions/setup-python": {"latest": "v5.0.0", "sha_to_tag": {}, "tags": ["v5.0.0"]}}
    return {**build_pipeline_data(repos, info), "error": "", "repos_scanned": 3, "finished": "2026-12-06T11:30:00Z"}


@pytest.fixture()
def client(monkeypatch):
    import base.portal
    import base.services.pipelines as svc
    import base.views.pipelines as views
    from base.app import create_app
    monkeypatch.setattr(base.portal, "read_managers", lambda: [EMAIL])
    monkeypatch.setattr(svc, "ensure_pipeline_scan", lambda force=False: None)
    monkeypatch.setattr(views, "append_audit", lambda *a: None)
    return create_app(validate=False).test_client()


def seed(monkeypatch, data, running=False):
    import base.services.pipelines as svc
    monkeypatch.setattr(svc, "_pipeline_scan", {"at": time.time(), "running": running, "data": data, "started": 0.0, "done": 2, "total": 5})


def get(client, path):
    response = client.get(path, headers=HEADERS)
    return response.status_code, response.get_data(as_text=True)


def test_nav_entry(monkeypatch, client):
    seed(monkeypatch, scan_data())
    code, body = get(client, "/manage/pipelines")
    assert code == 200 and 'href="/manage/pipelines"' in body


def test_statuses_in_data():
    data = scan_data()
    wf = next(r for r in data["repos"] if r["repo"] == "ITlusions/app")["workflows"][0]
    by_ref = {r["repo"] + r["path"]: r["status"] for r in wf["refs"]}
    assert by_ref["ITlusions/ci.github/workflows/build.yml"] == "Current"  # v1 covers v1.2.0
    assert by_ref["actions/checkout"] == "Outdated"
    assert by_ref["actions/cache"] == "Floating"
    assert by_ref["actions/setup-python"] == "Unresolved"
    assert wf["status"] == "Unresolved"
    assert set(data["central"]) == {"ITlusions/ci"}
    assert data["central"]["ITlusions/ci"]["consumers"][0]["repo"] == "ITlusions/app"
    assert "actions/checkout" in data["external"]


def test_repositories_tab_skips_repos_without_pipelines(monkeypatch, client):
    seed(monkeypatch, scan_data())
    _, body = get(client, "/manage/pipelines")
    assert "ITlusions/app" in body and "ITlusions/empty" not in body


def test_status_and_text_filters(monkeypatch, client):
    seed(monkeypatch, scan_data())
    _, body = get(client, "/manage/pipelines?status=Current")
    assert "ITlusions/ci" in body and "ITlusions/app" not in body
    _, body = get(client, "/manage/pipelines?q=nothing")
    assert "No repositories match" in body


def test_central_and_actions_tabs(monkeypatch, client):
    seed(monkeypatch, scan_data())
    _, body = get(client, "/manage/pipelines?tab=central")
    assert "/manage/pipelines/source?name=ITlusions%2Fci" in body and "v1.2.0" in body
    _, body = get(client, "/manage/pipelines?tab=actions")
    assert "actions/checkout" in body and "v4.2.2" in body


def test_first_scan_and_rescan_messages(monkeypatch, client):
    seed(monkeypatch, None)
    assert "First scan running" in get(client, "/manage/pipelines")[1]
    seed(monkeypatch, scan_data(), running=True)
    assert "Rescanning" in get(client, "/manage/pipelines")[1]


def test_scan_error_banner(monkeypatch, client):
    data = scan_data()
    data["error"] = "GitHub App can't read repository contents (HTTP 403)."
    seed(monkeypatch, data)
    assert "contents (HTTP 403)" in get(client, "/manage/pipelines")[1]


def test_failed_repos_and_rate_limit_notes(monkeypatch, client):
    data = scan_data()
    data.update(failed=7, skipped=3, rate_limited=True,
                failures=[{"repo": f"o/r{i}", "reason": f"o/r{i}: HTTP 404: x"} for i in range(5)])
    seed(monkeypatch, data)
    _, body = get(client, "/manage/pipelines")
    assert "7 repositories could not be scanned" in body and "o/r0: HTTP 404" in body and "and 2 more" in body
    assert "rate limit reached, scan incomplete" in body and "contents: read" not in body
    data.update(failed=1, failures=data["failures"][:1], rate_limited=False)
    assert "1 repository could not be scanned" in get(client, "/manage/pipelines")[1]


def test_repo_detail_has_diagram_and_refs(monkeypatch, client):
    seed(monkeypatch, scan_data())
    code, body = get(client, "/manage/pipelines/repo?name=ITlusions/app")
    assert code == 200 and "<svg" in body and "actions/checkout" in body and "Floating" in body
    assert "bbbbbbb" in body  # short sha
    assert "no workflow files" in get(client, "/manage/pipelines/repo?name=ITlusions/empty")[1]
    assert get(client, "/manage/pipelines/repo?name=Unknown/repo")[0] == 404
    assert get(client, "/manage/pipelines/repo")[0] == 404


def test_source_detail(monkeypatch, client):
    seed(monkeypatch, scan_data())
    code, body = get(client, "/manage/pipelines/source?name=ITlusions/ci")
    assert code == 200 and "central source" in body and "ITlusions/app" in body
    code, body = get(client, "/manage/pipelines/source?name=actions/checkout")
    assert code == 200 and "external source" in body
    assert get(client, "/manage/pipelines/source?name=x/y")[0] == 404


def test_markup_in_names_is_escaped(monkeypatch, client):
    data = scan_data()
    data["repos"][0]["repo"] = "ITlusions/<b>x</b>"
    seed(monkeypatch, data)
    _, body = get(client, "/manage/pipelines")
    assert "<b>x</b>" not in body and "&lt;b&gt;x&lt;/b&gt;" in body


def test_scan_posts_and_redirects(monkeypatch, client):
    seen = []
    import base.services.pipelines as svc
    monkeypatch.setattr(svc, "ensure_pipeline_scan", lambda force=False: seen.append(force))
    response = client.post("/manage/pipelines/scan", headers=HEADERS)
    assert response.status_code == 303 and response.headers["Location"].endswith("/manage/pipelines") and seen == [True]


def test_access_control(monkeypatch, client):
    seed(monkeypatch, scan_data())
    for path in ("/manage/pipelines", "/manage/pipelines/repo?name=a", "/manage/pipelines/source?name=a"):
        assert client.get(path).status_code == 403
    assert client.post("/manage/pipelines/scan").status_code == 403
    import base.portal
    monkeypatch.setattr(base.portal, "read_managers", lambda: ["other@x.nl"])
    assert client.get("/manage/pipelines", headers=HEADERS).status_code == 403
