"""The sections of one integration: scoped navigation and what each section shows."""

import re

import pytest

from base.views import integration_sections as sections
from integrations2.support import account, make_cr, text_of

ALL_TABS = [key for key, *_ in sections.SECTIONS]


def braincell(world, **kwargs):
    world.crs = [make_cr("itl-braincell", repo_name="ITL.BrainCell", read_audience="r:1", **kwargs)]


@pytest.mark.parametrize("tab", ALL_TABS + ["bogus", ""])
def test_every_section_renders_inside_the_scoped_navigation(world, client, tab):
    braincell(world)
    status, page = account(world, client, "itl-braincell", tab)
    assert status == 200
    assert 'aria-label="Integration"' in page and 'aria-label="Main"' not in page
    assert "All integrations" in page and 'href="/manage/integrations"' in page
    for label in ("Overview", "Activity log", "Access control (IAM)", "Diagnose and solve problems", "Configuration",
                  "Repositories", "Identity", "Properties", "Access failures", "Test workflow"):
        assert f"<span>{label}</span>" in page
    for group in ("Settings", "Monitoring", "Automation"):
        assert f'<div class="side-label">{group}</div>' in page
    active = tab if tab in ALL_TABS else "overview"
    current = re.findall(r'class="side-link active" href="([^"]+)"[^>]*aria-current="page"', page)
    assert len(current) == 1
    assert current[0].endswith("&amp;name=itl-braincell") if active == "overview" else current[0].endswith(f"&amp;tab={active}")
    # the collapse button and menu filter of the shell keep working
    assert 'id="sideToggle"' in page and 'id="sideFilter"' in page


def test_section_title_and_breadcrumb(world, client):
    braincell(world)
    _, page = account(world, client, "itl-braincell", "repo")
    assert "<h1>itl-braincell | Repositories</h1>" in page
    _, page = account(world, client, "itl-braincell")
    assert "<h1>itl-braincell</h1>" in page


def test_unknown_integration_is_a_404(world, client):
    status, _ = account(world, client, "missing")
    assert status == 404


# overview -------------------------------------------------------------------------------------

def test_overview_push_failed_alert_only_from_real_failure_data(world, client):
    braincell(world)
    _, page = account(world, client, "itl-braincell")
    assert "failed from CI" not in page
    world.failures = [{"when": "2026-12-06T03:48:00+00:00", "integration": "itl-braincell", "operation": "docker push", "run": "",
                       "error": "403 Forbidden: permission_denied: write_package"}]
    _, page = account(world, client, "itl-braincell")
    assert "Push failed from CI" in page and "12 min ago" in page and "permission_denied: write_package" in page
    assert "tab=diagnose" in page
    # another integration's failure is not shown here
    world.failures[0]["integration"] = "other-ci"
    _, page = account(world, client, "itl-braincell")
    assert "failed from CI" not in page


def test_overview_essentials_recent_activity_and_buttons(world, client):
    braincell(world)
    _, page = account(world, client, "itl-braincell")
    text = text_of(page)
    assert "Essentials" in text and "JSON view" in text and 'data-open="jsonView"' in page
    assert "Recent activity" in text and "Reconcile" in text
    assert "Refresh" in text and "Delete" in text
    assert "Re-provision" not in text  # nothing real to trigger per integration: not offered


def test_overview_json_view_is_the_integrations_own_document(world, client):
    braincell(world)
    _, page = account(world, client, "itl-braincell")
    assert '"clientId": "itl-braincell"' in page.replace("&#34;", '"')


# repositories ---------------------------------------------------------------------------------

def test_repositories_dropdown_from_github_with_last_repo_marker(world, client):
    braincell(world)
    world.org_repo_lists = {"ITlusions": [{"name": "ITL.BrainCell", "archived": False}, {"name": "ITL.Docs", "archived": False},
                                          {"name": "ITL.Archive", "archived": True}]}
    _, page = account(world, client, "itl-braincell", "repo")
    assert "last repo" in page and "ITlusions/ITL.BrainCell" in page
    assert '<option value="ITL.Docs">ITL.Docs</option>' in page
    assert '<option value="ITL.Archive" disabled>ITL.Archive (archived)</option>' in page
    assert 'value="ITL.BrainCell">' not in page  # already covered, not offered again
    assert "spec.repoName</code> to <code>spec.repoNames" in page
    assert 'action="/manage/accounts/add-repo"' in page


def test_repositories_falls_back_to_typing_when_github_is_unreadable(world, client):
    braincell(world)
    _, page = account(world, client, "itl-braincell", "repo")
    assert '<input type="text" name="repo"' in page and "could not be read from GitHub" in page


def test_repositories_multi_repo_has_no_last_marker(world, client):
    world.crs = [make_cr("multi-ci", repo_names=["A", "B"])]
    _, page = account(world, client, "multi-ci", "repo")
    assert "ITlusions/A" in page and "ITlusions/B" in page and "last repo" not in page


def test_repositories_for_non_oidc_explains_why_no_second_repo(world, client):
    world.crs = [make_cr("secret-ci", repo_name="S", strategy="client-secret")]
    _, page = account(world, client, "secret-ci", "repo")
    assert "cannot cover a second repo" in page and 'action="/manage/accounts/add-repo"' not in page


# access control -------------------------------------------------------------------------------

def test_iam_lists_oidc_identities_with_remove(world, client):
    world.crs = [make_cr("a-ci", repo_names=["R1", "R2"]), make_cr("b-ci", repo_name="R1"), make_cr("c-ci", repo_name="R1", strategy="client-secret")]
    _, page = account(world, client, "a-ci", "iam")
    text = text_of(page)
    assert "Repositories of this identity" in text and "Other identities on the same repositories" in text
    assert "Only github-oidc and forgejo-oidc identities are listed" in text
    assert "c-ci" not in text.replace("Grant", "")  # client-secret identities are not role assignments here
    body = re.findall(r'<form[^>]*remove-access.*?</form>', page, re.DOTALL)
    assert len(body) == 3  # a-ci R1, a-ci R2 (own block) and b-ci R1 (other identities)
    by_identity = {re.search(r'name="target" value="forgejo\|([^"]+)"', r).group(1) + "/" + re.search(r'name="repo" value="([^"]+)"', r).group(1): r for r in body}
    assert "disabled" not in by_identity["a-ci/R1"] and "disabled" not in by_identity["a-ci/R2"]
    assert "disabled" in by_identity["b-ci/R1"]  # b-ci covers only R1: it cannot be removed, only deleted


def test_iam_has_two_blocks_and_no_leading_slash(world, client):
    world.crs = [make_cr("a-ci", repo_names=["R1", "R2"]), make_cr("b-ci", repo_name="R1")]
    _, page = account(world, client, "a-ci", "iam")
    own, other = page.index("Repositories of this identity"), page.index("Other identities on the same repositories")
    assert own < other
    assert page.count("ITlusions/R1") == 2 and ">/R1<" not in page      # the organization is always shown
    block = page[other:]
    assert "b-ci" in block and "<a href=" in block                      # the other identity is listed and linked once


def test_iam_an_owner_identity_cannot_be_removed_from_its_own_repo(world, client):
    # a-ci was granted access to R2, which is the only repository of b-ci
    world.crs = [make_cr("a-ci", repo_names=["R1", "R2"], access="read"), make_cr("b-ci", repo_name="R2")]
    _, page = account(world, client, "a-ci", "iam")
    assert "belongs to that integration" in page
    assert "The only repository of this identity" not in page            # a-ci has two, so its own rows are removable


def test_iam_the_last_own_repository_is_not_removable(world, client):
    world.crs = [make_cr("a-ci", repo_name="R1")]
    _, page = account(world, client, "a-ci", "iam")
    assert "The only repository of this identity" in page and "No other github-oidc" in text_of(page)


def test_iam_org_wide_says_so(world, client):
    world.crs = [make_cr("wide-ci")]
    _, page = account(world, client, "wide-ci", "iam")
    assert "Org-wide identity" in text_of(page) and "Not applicable for an org-wide identity" in text_of(page)


def test_iam_grant_flyout_is_manager_form_with_identity_and_access(world, client):
    world.crs = [make_cr("a-ci", repo_name="R1"), make_cr("b-ci", repo_name="R2")]
    _, page = account(world, client, "a-ci", "iam")
    flyout = page[page.index('id="grantIdentity"'):]
    assert 'action="/manage/accounts/grant-access"' in flyout and "Applies on the next reconcile." in flyout
    assert 'value="forgejo|b-ci"' in flyout and '<option value="write">' in flyout and '<option value="read">' in flyout
    assert 'data-open="grantIdentity"' in page


# diagnose -------------------------------------------------------------------------------------

def test_diagnose_without_registry_data_says_no_data(world, client):
    braincell(world)
    _, page = account(world, client, "itl-braincell", "diagnose")
    text = text_of(page)
    assert "Push (write:package)" in text and "Read (read:package)" in text
    assert text.count("no data: no registry request recorded for this integration") == 2
    assert "Run checks" in text and "Open on GitHub" in text and "Suggested fix" in text


def test_diagnose_shows_real_push_and_read_results_and_a_fix(world, client):
    braincell(world)
    world.last = {("itl-braincell", "docker push"): {"when": "2026-12-06T03:48:00+00:00", "error": "403 Forbidden: permission_denied: write_package"},
                  ("itl-braincell", "docker pull"): {"when": "2026-12-06T03:48:00+00:00", "error": ""}}
    _, page = account(world, client, "itl-braincell", "diagnose")
    text = text_of(page)
    assert "403 Forbidden: permission_denied: write_package" in text and "succeeded · 12 min ago" in text
    assert "The identity has no write on this package" in text and "Check that team ci-publishers has write access" in text


def test_diagnose_with_an_unavailable_source_does_not_claim_results(world, client, monkeypatch):
    from base.services import access_failures
    braincell(world)
    monkeypatch.setattr(access_failures, "SOURCE_AVAILABLE", False, raising=False)
    world.last = {("itl-braincell", "docker push"): {"error": "should not be shown"}}
    _, page = account(world, client, "itl-braincell", "diagnose")
    assert "should not be shown" not in page and "the registry access-failure source is not available" in page


def test_diagnose_survives_the_access_failure_functions_missing_or_raising(world, client, monkeypatch):
    from base.services import access_failures
    braincell(world)
    monkeypatch.delattr(access_failures, "last_result")
    monkeypatch.setattr(access_failures, "list_failures", lambda **kw: (_ for _ in ()).throw(RuntimeError("log unreadable")))
    for tab in ("overview", "diagnose", "failures"):
        assert account(world, client, "itl-braincell", tab)[0] == 200


def test_diagnose_app_not_installed_fix(world, client):
    braincell(world)
    world.installed = {"ITlusions": False}
    _, page = account(world, client, "itl-braincell", "diagnose")
    assert "The GitHub App is not installed on this repo" in page


# access failures ------------------------------------------------------------------------------

def test_failures_section_states(world, client, monkeypatch):
    from base.services import access_failures
    braincell(world)
    _, page = account(world, client, "itl-braincell", "failures")
    assert "No access failures" in page and "last 24 hours" in page
    world.failures = [{"when": "2026-12-06T02:58:00+00:00", "integration": "itl-braincell", "operation": "docker push", "run": "run #96",
                       "error": "403 Forbidden: permission_denied: write_package"}]
    _, page = account(world, client, "itl-braincell", "failures")
    text = text_of(page)
    assert "docker push" in text and "run #96" in text and "1 hour ago" in text and "permission_denied: write_package" in text
    monkeypatch.setattr(access_failures, "SOURCE_AVAILABLE", False, raising=False)
    monkeypatch.setattr(access_failures, "MISSING_SOURCE", "No log names the user.", raising=False)
    _, page = account(world, client, "itl-braincell", "failures")
    assert "not a statement that nothing failed" in page and "No log names the user." in page and "permission_denied" not in page


# identity -------------------------------------------------------------------------------------

def test_identity_empty_state_and_bindings(world, client):
    braincell(world)
    _, page = account(world, client, "itl-braincell", "identity")
    assert "No identity bindings for this repo yet." in page and "Add binding" in page
    world.bindings = [{"name": "ci-braincell", "mode": "Job", "audience": "itl-braincell", "subject": "repo:ITlusions/ITL.BrainCell:*",
                       "target": "Forgejo team ci-publishers", "state": "Active", "url": "/manage/identity/x"},
                      {"name": "evil", "url": "javascript:alert(1)"}, "not a dict"]
    _, page = account(world, client, "itl-braincell", "identity")
    assert "ci-braincell" in page and "repo:ITlusions/ITL.BrainCell:*" in page and 'href="/manage/identity/x"' in page
    assert "javascript:" not in page and "No identity bindings" not in page


def test_identity_section_without_the_identity_service_function(world, client, monkeypatch):
    from base.services import identity
    braincell(world)
    monkeypatch.delattr(identity, "bindings_for_integration")
    _, page = account(world, client, "itl-braincell", "identity")
    assert "No identity bindings for this repo yet." in page


# properties, configuration, workflow -----------------------------------------------------------

def test_properties_rows_are_the_real_spec(world, client):
    braincell(world)
    _, page = account(world, client, "itl-braincell", "properties")
    text = text_of(page)
    for label, value in (("Client ID", "itl-braincell"), ("Auth strategy", "github-oidc"), ("Team", "ci-publishers"),
                         ("Bot user", "itl-braincell-bot"), ("Read audience", "r:1"), ("Audience", "u:25:abc")):
        assert f"{label} {value}" in text


def test_configuration_save_and_discard_in_the_command_bar_without_admin_level(world, client):
    braincell(world)
    _, page = account(world, client, "itl-braincell", "edit")
    assert 'form="editForm"' in page and 'id="editForm"' in page and "Discard" in page
    assert 'action="/manage/accounts/edit"' in page
    levels = re.findall(r'<option value="(\w+)"[^>]*>\1</option>', page[page.index('name="accessLevel"'):][:300])
    assert levels == ["write", "read"]
    for strategy in ("client-secret", "signed-jwt", "github-oidc", "forgejo-oidc"):
        assert f'<option value="{strategy}"' in page
    assert "admin" not in re.findall(r"<option[^>]*>([^<]*)</option>", page)


def test_test_workflow_section_holds_the_oidc_workflow(world, client):
    braincell(world)
    _, page = account(world, client, "itl-braincell", "workflow")
    assert 'id="diagWorkflow"' in page and "id-token: write" in page
    world.crs = [make_cr("secret-ci", repo_name="S", strategy="client-secret")]
    _, page = account(world, client, "secret-ci", "workflow")
    assert "No automated push/pull test" in page and "diagWorkflow" not in page


# activity -------------------------------------------------------------------------------------

def test_activity_attributes_only_what_identifies_the_integration(world, client):
    braincell(world)
    world.runs = [
        {"name": "rec-3", "startTime": "2026-12-06T03:55:00Z", "completionTime": "2026-12-06T03:55:30Z", "outcome": "succeeded"},
        {"name": "rec-2", "startTime": "2026-12-06T03:30:00Z", "completionTime": "", "outcome": "failed"},
    ]
    world.run_logs = {"rec-3": "reconciling itl-braincell ... ok", "rec-2": "reconciling other-ci ... boom"}
    world.audit_entries = [
        {"at": "2026-12-06T03:40:00+00:00", "who": "niels", "action": "Patched spec", "target": "itl-braincell: accessLevel → read"},
        {"at": "2026-12-06T03:41:00+00:00", "who": "niels", "action": "Granted access", "target": "other-ci → ITL.BrainCell (write)"},
        {"at": "2026-12-06T03:42:00+00:00", "who": "niels", "action": "Added repo", "target": "itl-braincell → ITL.Docs"},
        {"at": "2026-12-06T03:43:00+00:00", "who": "niels", "action": "Re-provisioned", "target": "ITlusions/ITL.BrainCell"},
        {"at": "2026-12-06T03:44:00+00:00", "who": "niels", "action": "Requested deletion", "target": "itl-braincell-extra"},
    ]
    _, page = account(world, client, "itl-braincell", "activity")
    text = text_of(page)
    assert "cluster-wide" in text
    assert "Patched spec" in text and "Added repo" in text
    assert "Granted access" not in text and "Re-provisioned" not in text and "Requested deletion" not in text
    assert page.count('<span class="pill pill-blue">named in log</span>') == 1
    assert 'href="/manage/activity/run?name=rec-3"' in page
    # newest first: audit 03:42 before 03:40 before the 03:30 run
    assert page.index("Added repo") < page.index("Patched spec") < page.index("rec-2")
    assert "by niels" in text


def test_activity_empty(world, client):
    braincell(world)
    _, page = account(world, client, "itl-braincell", "activity")
    assert "No activity yet" in page


def test_audit_target_name_rules():
    name = sections.audit_target_name
    assert name("itl-x: a → b") == "itl-x" and name("itl-x → repo (write)") == "itl-x" and name("itl-x") == "itl-x"
    assert name("") == "" and name(None) == ""


def test_run_mentions_unreadable_logs_are_unknown(world, monkeypatch):
    world.run_logs = {"r1": "(logs unavailable: nope)", "r2": ""}
    assert sections.run_mentions("r1", "x") is None and sections.run_mentions("r2", "x") is None
    assert sections.run_mentions("missing", "x") is None
