"""GET pages: dashboard, overview, integrations, reprovision, account tabs."""

import pytest

from manage.support import assert_matches_reference, make_cr

LONG_NAME = "a-very-long-integration-name-" + "x" * 80 + "-ci"


def typical_world(world):
    world.crs = [
        make_cr("itl-website-ci", repo_name="ITL.Website",
                message="itl-website-ci-bot is a member of ITlusions/ci-write-itl-website (id 17)"),
        make_cr("itl-portal-ci", created="2026-11-01T10:00:00Z", repo_names=["ITL.Portal", "ITL.Website"],
                phase="Failed", access="read", audience="", message="PUT .../teams -> HTTP 404",
                reconciled="2026-12-06T03:31:00+00:00"),
        make_cr("itlc-plugins-ci", created="2026-12-06T01:00:00Z", repo_name="ITL.ControlPlane.CLI.Plugins",
                strategy="client-secret", phase="", audience="", reconciled=""),
        make_cr("signed-ci", repo_name="Signed", strategy="signed-jwt", annotations={
            "ci.itl.io/delete-requested": "true", "ci.itl.io/delete-requested-by": "someone",
            "ci.itl.io/delete-requested-at": "2026-12-06T02:00:00Z"}),
        make_cr("org-wide-ci", team="", strategy="forgejo-oidc", provider="forgejo", read_audience="r:1"),
    ]
    world.runs = [
        {"name": "ci-integration-reconciler-3", "startTime": "2026-12-06T03:55:00Z", "completionTime": "", "outcome": "running"},
        {"name": "ci-integration-reconciler-2", "startTime": "2026-12-06T03:30:00Z", "completionTime": "2026-12-06T03:30:12Z", "outcome": "succeeded"},
        {"name": "ci-integration-reconciler-1", "startTime": "2026-12-06T03:25:00Z", "completionTime": "", "outcome": "failed"},
        {"name": "ci-integration-reconciler-0", "startTime": "", "completionTime": "", "outcome": "failed"},
    ]
    world.installed = {"ITlusions": True}


@pytest.mark.parametrize("path", ["/manage", "/manage?x=1"])
def test_dashboard_typical(world, client, path):
    typical_world(world)
    assert_matches_reference(world, client, "GET", path)


def test_dashboard_empty(world, client):
    world.app_configured = False
    assert_matches_reference(world, client, "GET", "/manage")


def test_dashboard_edge_data(world, client):
    world.crs = [
        make_cr(LONG_NAME, repo_name="Repo'With\"Quotes", strategy="", phase="Failed", message="it's <broken> & \"bad\""),
        make_cr("pending-ci", phase="Pending", created="", reconciled=""),
    ]
    world.runs = [{"name": "run<1>", "startTime": "2026-12-06T03:00:00Z", "completionTime": "2026-12-06T03:00:00Z", "outcome": "succeeded"}]
    world.installed = {"ITlusions": False}
    world.org_ids = {"ITlusions": 42}
    assert_matches_reference(world, client, "GET", "/manage")


def test_dashboard_all_ready_and_all_clear(world, client):
    world.crs = [make_cr("one-ci", repo_name="One")]
    world.installed = {"ITlusions": True}
    assert_matches_reference(world, client, "GET", "/manage")


def test_overview_configured(world, client):
    typical_world(world)
    world.managers = ["manager@example.test", "team:ITlusions/platform"]
    assert_matches_reference(world, client, "GET", "/manage/overview")


def test_overview_not_configured_multiple_orgs(world, client):
    typical_world(world)
    world.app_configured = False
    world.credentials = {}
    world.orgs = {"ITlusions", "Other<Org>", "ThirdOrg"}
    world.installed = {"ITlusions": True, "Other<Org>": False, "ThirdOrg": None}
    world.org_ids = {"Other<Org>": 7}
    assert_matches_reference(world, client, "GET", "/manage/overview")


def test_overview_no_orgs_no_slug(world, client):
    world.orgs = set()
    world.credentials = {"slug": "  ", "app_id": None}
    assert_matches_reference(world, client, "GET", "/manage/overview")


def test_integrations_typical_and_filter(world, client):
    typical_world(world)
    assert_matches_reference(world, client, "GET", "/manage/integrations")
    assert_matches_reference(world, client, "GET", "/manage/integrations?q=web%22site")


def test_integrations_empty(world, client):
    assert_matches_reference(world, client, "GET", "/manage/integrations")


def test_reprovision_picker(world, client):
    world.crs = [make_cr("itl-website-ci", repo_name="ITL.Website")]
    world.orgs = {"ITlusions", "Empty"}
    world.repos = {"ITlusions": ["ITL.Website", "ITL.Portal", "Odd'Repo"]}
    assert_matches_reference(world, client, "GET", "/manage/reprovision")


def test_reprovision_no_repos(world, client):
    assert_matches_reference(world, client, "GET", "/manage/reprovision")


ACCOUNT_VARIANTS = ["itl-website-ci", "itl-portal-ci", "itlc-plugins-ci", "signed-ci", "org-wide-ci"]


@pytest.mark.parametrize("name", ACCOUNT_VARIANTS)
@pytest.mark.parametrize("tab", ["overview", "edit", "repo", "diagnose", "bogus", ""])
def test_account_tabs(world, client, name, tab):
    typical_world(world)
    suffix = f"&tab={tab}" if tab else ""
    assert_matches_reference(world, client, "GET", f"/manage/accounts?ns=forgejo&name={name}{suffix}")


@pytest.mark.parametrize("installed", [True, False, None])
def test_account_diagnose_app_installed_states(world, client, installed):
    typical_world(world)
    world.installed = {"ITlusions": installed}
    world.crs.append(make_cr("odd-ci", repo_name="Odd", message="doesn't exist on Forgejo yet"))
    assert_matches_reference(world, client, "GET", "/manage/accounts?ns=forgejo&name=odd-ci&tab=diagnose")


def test_account_diagnose_workflow_without_read_audience(world, client):
    world.crs = [make_cr("plain-ci", repo_name="Plain")]
    assert_matches_reference(world, client, "GET", "/manage/accounts?ns=forgejo&name=plain-ci&tab=diagnose")


def test_account_long_and_quoted_names(world, client):
    world.crs = [make_cr(LONG_NAME, repo_name="Repo", message="it's \"odd\" & <b>")]
    world.crs.append(make_cr("other-ci", repo_names=["Repo"]))
    for tab in ("overview", "repo", "diagnose"):
        assert_matches_reference(world, client, "GET", f"/manage/accounts?ns=forgejo&name={LONG_NAME}&tab={tab}")


def test_account_not_found(world, client):
    typical_world(world)
    assert_matches_reference(world, client, "GET", "/manage/accounts?ns=forgejo&name=missing-ci")


def test_account_bare_path_is_404(world, client):
    assert_matches_reference(world, client, "GET", "/manage/accounts")


def test_unauthenticated_and_unauthorized(world, client):
    assert_matches_reference(world, client, "GET", "/manage", identity="")
    world.managers = ["someone-else@example.test"]
    assert_matches_reference(world, client, "GET", "/manage")
    assert_matches_reference(world, client, "GET", "/manage/accounts?ns=a&name=b")
