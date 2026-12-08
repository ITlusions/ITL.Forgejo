"""The three service pages: Diagnose and solve, GitHub App, Forgejo. One fake world (GitHub, Forgejo, the cluster),
requests through the Flask test client."""

import urllib.error
from pathlib import Path

import pytest
from snapshots import Snapshots

from base.services import (
    access_failures,
    ciintegrations,
    credentials,
    diagnose,
    forgejo,
    forgejo_status,
    github,
    github_app,
    nav_counts,
)

snap = Snapshots("newpages")

MANAGER = "manager@example.test"
HEADERS = {"X-Auth-Request-Email": MANAGER}
ORGS = {"ITlusions", "ITlusions-Labs"}
SECRET = "TOP-SECRET-VALUE-123"


def http_error(code):
    return urllib.error.HTTPError("https://api.github.com/x", code, "x", {}, None)


def make_ci(name, phase="Ready", message="", provider="github", org="ITlusions", strategy="github-oidc", deleting=False):
    return {"namespace": "forgejo", "name": name, "age": "", "clientId": name, "org": "ITlusions", "repoProvider": provider,
            "repoOrg": org, "repoName": name, "repoNames": [], "deleteRequested": deleting, "authStrategy": strategy,
            "teamName": "ci-publishers", "accessLevel": "write", "scope": "write:package", "phase": phase, "audience": "",
            "lastReconcileTime": "", "message": message}


class World:
    def __init__(self):
        self.cis = []
        self.app = {"id": 6078637, "slug": "itl-ci-onboarding", "name": "itl-ci-onboarding", "owner": {"login": "ITlusions"},
                    "permissions": {"metadata": "read", "members": "read", "contents": "read"}, "events": ["repository"],
                    "client_secret": SECRET, "pem": SECRET, "webhook_secret": SECRET}
        self.installs = {"ITlusions": {"id": 11, "permissions": {"metadata": "read", "members": "read", "contents": "read"},
                                       "html_url": "https://github.com/organizations/ITlusions/settings/installations/11"}}
        self.app_error = None
        self.calls = []

    def request(self, method, path, jwt=None):
        self.calls.append(path)
        if path == "/app":
            if self.app_error:
                raise self.app_error
            return self.app
        org = path.split("/")[2]
        if path.endswith("/installation"):
            if org in self.installs:
                return self.installs[org]
            raise http_error(404)
        raise AssertionError(path)


@pytest.fixture
def world(monkeypatch, tmp_path):
    w = World()
    (tmp_path / "app_id").write_text("6078637")
    (tmp_path / "slug").write_text("itl-ci-onboarding")
    (tmp_path / "pem").write_text(SECRET)
    monkeypatch.setattr(credentials, "CREDENTIALS_DIR", str(tmp_path))
    monkeypatch.setattr(github, "_github_app_request", w.request)
    monkeypatch.setattr(github, "resolve_org_ids", lambda orgs: {o: 100 + i for i, o in enumerate(sorted(orgs))})
    monkeypatch.setattr(ciintegrations, "list_ciintegrations", lambda: list(w.cis))
    monkeypatch.setattr("base.portal.read_managers", lambda: [MANAGER])
    for module in (github_app, diagnose, __import__("base.views.github_app", fromlist=["x"])):
        monkeypatch.setattr(module, "ALLOWED_ORGS", ORGS)
    monkeypatch.setattr(github_app.time, "sleep", lambda s: None)
    github_app.refresh()
    nav_counts.reset()
    yield w
    github_app.refresh()
    nav_counts.reset()


@pytest.fixture
def client(world):
    # Only the blueprints under test (plus setup, which owns the remove POST the page links to): the page
    # tests then do not depend on every other area importing cleanly.
    from importlib import import_module

    from flask import Flask
    app = Flask("base", template_folder=str(Path(__file__).resolve().parents[2] / "src" / "templates"))
    for name in ("diagnose", "github_app", "forgejo_status", "setup"):
        app.register_blueprint(import_module(f"base.routers.{name}").bp)
    return app.test_client()


def get(client, path):
    response = client.get(path, headers=HEADERS)
    return response.status_code, response.get_data(as_text=True)


# permissions logic

def test_missing_and_beyond_permissions():
    assert github_app.missing_permissions({"contents": "read", "members": "write"}, {"contents": "read", "members": "read"}) == {"members": "write"}
    assert github_app.missing_permissions({"contents": "read"}, {}) == {"contents": "read"}
    assert github_app.missing_permissions({"contents": "read"}, {"contents": "write"}) == {}
    expected = {"metadata": "read", "members": "read"}
    assert github_app.beyond_permissions({"metadata": "read", "members": "write", "issues": "read"}, expected) == {
        "members": "write", "issues": "read"}


# GitHub App page

def test_github_app_page_real_permissions_missing_and_beyond(client, world):
    world.app["permissions"] = {"metadata": "read", "members": "read", "contents": "read", "administration": "write"}
    world.installs["ITlusions"]["permissions"] = {"metadata": "read", "members": "read"}
    status, page = get(client, "/manage/github-app")
    assert status == 200
    assert "administration: write, contents: read, members: read, metadata: read" in page.replace("&amp;", "&")
    assert "Installation on ITlusions has fewer permissions than the App requests" in page
    assert "Missing: administration: write, contents: read." in page
    assert "https://github.com/organizations/ITlusions/settings/installations/11" in page
    assert "Permission beyond what the portal uses: administration: write" in page
    assert "fix-row bad" in page  # write permission is flagged as the strong warning


def test_github_app_page_warns_when_a_permission_is_higher_than_expected(client, world):
    # members is expected at read; the App and the installation both hold write
    world.app["permissions"] = {"metadata": "read", "members": "write", "contents": "read"}
    world.installs["ITlusions"]["permissions"] = {"metadata": "read", "members": "write", "contents": "read"}
    status, page = get(client, "/manage/github-app")
    assert status == 200
    assert "Permission higher than expected: members: write (expected: read)" in page
    assert "Lower it to read" in page
    assert "fix-row bad" in page  # write where read is expected is the strong warning
    assert "Permission beyond what the portal uses: members" not in page  # not reported twice


def test_a_lower_level_than_expected_is_not_a_warning(client, world):
    world.installs["ITlusions"]["permissions"] = {"metadata": "read", "members": "read"}  # contents missing is a different banner
    _, page = get(client, "/manage/github-app")
    assert "Permission higher than expected" not in page


def test_github_app_page_clean_when_permissions_match(client, world):
    status, page = get(client, "/manage/github-app")
    assert status == 200
    assert "fewer permissions than the App requests" not in page and "Permission beyond what the portal uses" not in page
    assert "Granted permissions match" in page
    snap.check(page, html=True)


def test_org_table_install_links_and_bulk_form(client, world):
    _, page = get(client, "/manage/github-app")
    assert "Installed" in page and "Not installed" in page
    assert "https://github.com/apps/itl-ci-onboarding/installations/new/permissions?target_id=" in page
    assert 'name="install" value="ITlusions-Labs"' in page and 'value="ITlusions"' not in page.split('name="install"')[1][:40]
    assert "Install on checked orgs" in page
    _, picked = get(client, "/manage/github-app?install=ITlusions-Labs&install=Evil&install=ITlusions")
    assert "Install on ITlusions-Labs" in picked and "Install on Evil" not in picked and "Install on ITlusions<" not in picked


def test_delete_configuration_reuses_remove_flow_with_typed_confirmation(client, world):
    _, page = get(client, "/manage/github-app")
    assert 'action="/manage/app/remove"' in page
    assert 'data-confirm="itl-ci-onboarding"' in page and "Delete configuration" in page


def test_json_view_has_the_app_and_no_secrets(client, world):
    _, page = get(client, "/manage/github-app")
    assert 'data-open="app-json"' in page and 'id="app-json"' in page
    assert "&#34;slug&#34;: &#34;itl-ci-onboarding&#34;" in page
    assert SECRET not in page
    data = github_app.app_json()
    assert set(data) == {"slug", "name", "id", "owner", "webhook", "events", "permissions", "configured", "orgs"}
    assert SECRET not in repr(data)


def test_github_unreadable_is_reported_not_invented(client, world):
    world.app_error = http_error(401)
    status, page = get(client, "/manage/github-app")
    assert status == 200
    assert "Could not read the App from GitHub (GitHub answered HTTP 401)" in page
    assert "unknown (GitHub could not be read)" in page


def test_not_configured_shows_setup_link(client, world, monkeypatch, tmp_path):
    monkeypatch.setattr(credentials, "CREDENTIALS_DIR", str(tmp_path / "missing"))
    _, page = get(client, "/manage/github-app")
    assert "No GitHub App configured" in page and 'href="/setup"' in page


def test_refresh_drops_the_cache(client, world):
    get(client, "/manage/github-app")
    first = len(world.calls)
    get(client, "/manage/github-app")
    assert len(world.calls) == first  # served from cache
    get(client, "/manage/github-app?refresh=1")
    assert len(world.calls) > first


def test_pages_need_a_manager(client, world):
    for path in ("/manage/github-app", "/manage/diagnose", "/manage/forgejo"):
        assert client.get(path).status_code == 403


# Diagnose and solve

def test_problems_cover_every_kind(world, monkeypatch):
    world.cis = [
        make_ci("ok-one"),
        make_ci("team-one", "Failed", "team ci-publishers not found in ITlusions"),
        make_ci("broken-one", "Failed", "Forgejo said 500"),
        make_ci("new-one", "Pending"),
        make_ci("going", "Failed", "x", deleting=True),
        make_ci("forgejo-one", provider="forgejo", org="Elsewhere"),
    ]
    found = {(p["kind"], p["title"]): p for p in diagnose.problems()}
    assert set(found) == {("team", "team-one"), ("failed", "broken-one"), ("pending", "new-one"), ("app_missing", "ITlusions-Labs")}
    assert found[("failed", "broken-one")]["action"] == "Diagnose" and found[("failed", "broken-one")]["detail"] == "Forgejo said 500"
    assert found[("pending", "new-one")]["action"] == "Open"
    assert found[("app_missing", "ITlusions-Labs")]["action"] == "Install"
    assert found[("app_missing", "ITlusions-Labs")]["href"].startswith("https://github.com/apps/itl-ci-onboarding/installations/new")


def test_app_missing_for_a_repo_org_outside_allowed_orgs(world):
    world.cis = [make_ci("a", org="Outside"), make_ci("b", org="Outside")]
    found = [p for p in diagnose.problems() if p["kind"] == "app_missing" and p["title"] == "Outside"]
    assert len(found) == 1 and "2 integrations" in found[0]["detail"]


def test_unknown_installation_state_is_not_a_problem(world, monkeypatch):
    def flaky(method, path, jwt=None):
        raise http_error(500)

    monkeypatch.setattr(github, "_github_app_request", flaky)
    assert [p for p in diagnose.problems() if p["kind"] == "app_missing"] == []


def test_denials_included_when_the_source_exists(world, monkeypatch):
    monkeypatch.setattr(access_failures, "list_failures", lambda: [
        {"integration": "itl-braincell", "error": "403 Forbidden", "at": "2026-12-06T10:00:00+00:00"},
        {"integration": "itl-braincell", "error": "401 newer", "at": "2026-12-06T11:00:00+00:00"},
        {"integration": "", "error": "unknown identity"},
    ], raising=False)
    denials = [p for p in diagnose.problems() if p["kind"] == "denial"]
    assert [(d["title"], d["detail"]) for d in denials] == [("itl-braincell", "401 newer")]


def test_denial_source_failure_hides_nothing_else(world, monkeypatch):
    def boom():
        raise RuntimeError("log unreadable")

    monkeypatch.setattr(access_failures, "list_failures", boom, raising=False)
    world.cis = [make_ci("new-one", "Pending")]
    assert [p["kind"] for p in diagnose.problems()] == ["pending", "app_missing"]


def test_diagnose_page_rows_actions_and_run_all_checks(client, world):
    world.cis = [make_ci("broken-one", "Failed", "Forgejo said 500"), make_ci("new-one", "Pending")]
    status, page = get(client, "/manage/diagnose")
    assert status == 200
    assert "Problems found (3)" in page
    assert "broken-one" in page and "Forgejo said 500" in page and "Pending first reconcile" in page
    assert ">Diagnose</a>" in page and ">Install</a>" in page and ">Open</a>" in page
    assert "Run all checks" in page and "Checked again at" not in page
    snap.check(page, html=True)
    before = len(world.calls)
    _, again = get(client, "/manage/diagnose?refresh=1")
    assert len(world.calls) > before and "Checked again at" in again


def test_diagnose_page_empty_state(client, world):
    world.installs["ITlusions-Labs"] = {"id": 12, "permissions": {}}
    _, page = get(client, "/manage/diagnose")
    assert "Problems found (0)" in page and "No problems found" in page


# Forgejo page

class Forgejo:
    def __init__(self):
        self.routes = {
            "/version": {"version": "11.0.0"},
            "/user": {"login": "ci-onboarding"},
            "/orgs/ITlusions/repos?limit=30": [{"name": "a", "has_actions": True}, {"name": "b", "has_actions": False}],
        }
        self.tokens_seen = []

    def get_json(self, url, headers, timeout=15):
        self.tokens_seen.append(headers.get("Authorization", ""))
        path = url.split("/api/v1", 1)[1]
        value = self.routes[path]
        if isinstance(value, Exception):
            raise value
        return value


@pytest.fixture
def fg(world, monkeypatch):
    f = Forgejo()
    monkeypatch.setattr(forgejo, "get_json", f.get_json)
    monkeypatch.setattr(forgejo, "_forgejo_packages_token", lambda: SECRET)
    monkeypatch.setattr(forgejo, "package_owners", lambda: ["ITlusions"])
    monkeypatch.setattr(forgejo_status.time, "sleep", lambda s: None)
    forgejo_status._last.clear()
    yield f
    forgejo_status._last.clear()


def states(result):
    return {c["key"]: c["state"] for c in result["checks"]}


def test_forgejo_page_before_testing_makes_no_calls(client, fg):
    _, page = get(client, "/manage/forgejo")
    assert "Not tested yet" in page and "git.itlusions.com" in page and fg.tokens_seen == []
    snap.check(page, html=True)


def test_forgejo_all_good_and_oidc_reported_honestly(client, fg):
    status, page = get(client, "/manage/forgejo?test=1")
    assert status == 200
    assert "Forgejo 11.0.0" in page and "service account ci-onboarding" in page
    assert "Actions unit is on for 1 of 2 sampled repositories" in page
    assert "Forgejo has no API for the instance-level" in page
    assert "Cannot be tested from the portal" in page and "were empty" in page and "No integration uses forgejo-oidc" in page
    assert SECRET not in page
    _, cached = get(client, "/manage/forgejo")
    assert "Last tested" in cached  # the last result stays visible without re-running


def test_forgejo_oidc_lists_integrations_that_depend_on_it(client, fg, world):
    world.cis = [make_ci("fj", provider="forgejo", strategy="forgejo-oidc")]
    _, page = get(client, "/manage/forgejo?test=1")
    assert "1 integration(s) use forgejo-oidc: fj" in page


def test_forgejo_token_rejected(fg):
    fg.routes["/user"] = urllib.error.HTTPError("u", 401, "x", {}, None)
    result = forgejo_status.run_checks()
    assert states(result)["token"] == "bad" and states(result)["reachable"] == "ok"
    assert SECRET not in repr(result)


def test_forgejo_without_token_says_so(fg, monkeypatch):
    monkeypatch.setattr(forgejo, "_forgejo_packages_token", lambda: "")
    result = forgejo_status.run_checks()
    assert states(result)["token"] == "none" and "No service token" in result["checks"][1]["detail"]
    assert all(t == "" for t in fg.tokens_seen)


def test_forgejo_unreachable_skips_the_rest(fg):
    fg.routes["/version"] = urllib.error.URLError("name resolution failed")
    result = forgejo_status.run_checks()
    assert states(result) == {"reachable": "bad", "token": "none", "actions": "none", "oidc": "warn"}
    assert "name resolution failed" in result["checks"][0]["detail"]


def test_forgejo_actions_off_everywhere_is_a_warning_not_a_claim(fg):
    fg.routes["/orgs/ITlusions/repos?limit=30"] = [{"name": "a", "has_actions": False}]
    assert states(forgejo_status.run_checks())["actions"] == "warn"
    fg.routes["/orgs/ITlusions/repos?limit=30"] = urllib.error.HTTPError("u", 403, "x", {}, None)
    result = forgejo_status.run_checks()
    assert states(result)["actions"] == "none" and "HTTP 403" in result["checks"][2]["detail"]
