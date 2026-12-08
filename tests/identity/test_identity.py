"""Identity: bindings derived from real CIIntegrations, the pure Test & use evaluation, cluster trust preview, add and revoke."""

from datetime import UTC, datetime

import pytest
from snapshots import Snapshots

from base.app import create_app
from base.services import audit, ciintegrations, kube, nav_counts
from base.services import identity as svc

snap = Snapshots("identity")
EMAIL = "manager@example.test"
HEADERS = {"X-Auth-Request-Email": EMAIL}


def cr(name, *, strategy="github-oidc", repo_name="", repo_names=None, org="ITlusions", access="write", audience="u:1:abc",
       read_audience="u:1:def", phase="Ready", annotations=None, skip_read=False):
    spec = {"clientId": name, "forgejoUsername": f"{name}-bot", "org": org, "repoOrg": org, "authStrategy": strategy,
            "repoProvider": "github" if strategy == "github-oidc" else "forgejo", "accessLevel": access,
            "teamName": "ci-publishers", "scope": "write:package", "skipReadAccess": skip_read}
    if repo_name:
        spec["repoName"] = repo_name
    if repo_names:
        spec["repoNames"] = repo_names
    status = {"phase": phase, "audience": audience, "readAudience": read_audience,
              "lastReconcileTime": "2026-12-06T03:30:09+00:00", "message": ""}
    meta = {"namespace": "forgejo", "name": name, "creationTimestamp": "2026-12-05T10:00:00Z"}
    if annotations:
        meta["annotations"] = annotations
    return {"metadata": meta, "spec": spec, "status": status}


class FakeKube:
    def __init__(self, crs=None, fail=False):
        self.crs, self.fail, self.applied, self.replaced = list(crs or []), fail, [], []

    def list_custom_objects(self, *_):
        if self.fail:
            raise RuntimeError("apiserver down")
        return self.crs

    def get_custom_object(self, _g, _v, _p, ns, name):
        return next((c for c in self.crs if c["metadata"]["name"] == name), None)

    def apply_custom_object(self, _g, _v, _p, ns, name, body):
        self.applied.append((name, body))
        self.crs.append({**body, "status": {}})

    def replace_custom_object(self, _g, _v, _p, ns, name, body):
        self.replaced.append((name, body))

    def get_configmap(self, *_):
        return None


FROZEN_NOW = datetime(2026, 12, 6, 4, 0, 0, tzinfo=UTC)


class FrozenDatetime(datetime):
    """Relative times ("3 hours ago") on the pages must not depend on the day the suite runs."""

    @classmethod
    def now(cls, tz=None):
        return FROZEN_NOW if tz is None else FROZEN_NOW.astimezone(tz)


@pytest.fixture
def world(monkeypatch):
    fake = FakeKube([
        cr("cli-ci", repo_name="ITL.CLI"),
        cr("multi-ci", repo_names=["a", "b"], access="read"),
        cr("wide-ci", strategy="forgejo-oidc"),
        cr("secret-ci", strategy="client-secret", repo_name="x"),
    ])
    monkeypatch.setattr(kube, "get_kube", lambda: fake)
    monkeypatch.setattr(svc, "CR_NAMESPACE", "forgejo")
    monkeypatch.setattr(svc, "ALLOWED_ORGS", {"ITlusions"})
    from base import portal
    monkeypatch.setattr(portal, "read_managers", lambda: [EMAIL])
    from base import layout
    monkeypatch.setattr(layout, "datetime", FrozenDatetime)
    log = []
    monkeypatch.setattr(audit, "append_audit", lambda who, action, target: log.append((who, action, target)))
    monkeypatch.setattr(audit, "read_audit", lambda: [
        {"at": "2026-12-06T01:00:00+00:00", "who": EMAIL, "action": "Patched spec", "target": "cli-ci: accessLevel"},
        {"at": "2026-12-06T02:00:00+00:00", "who": EMAIL, "action": "Patched spec", "target": "other-ci"}])
    nav_counts.reset()
    nav_counts.register_provider("identity", svc.nav_count)  # reset() drops area providers
    fake.audit = log
    return fake


@pytest.fixture
def client(world):
    return create_app(validate=False).test_client()


def get(client, path):
    response = client.get(path, headers=HEADERS)
    return response.status_code, response.get_data(as_text=True)


def post(client, path, body):
    response = client.post(path, data=body, headers=HEADERS, content_type="application/x-www-form-urlencoded")
    return response.status_code, response.get_data(as_text=True)


def by_name(name):
    return next(b for b in svc.list_bindings()[0] if b["name"] == name)


# -- model --------------------------------------------------------------------------------------------------------


def test_only_oidc_strategies_are_bindings(world):
    names = [b["name"] for b in svc.list_bindings()[0]]
    assert names == ["cli-ci", "multi-ci", "wide-ci"]


def test_github_single_repo_rule_and_target(world):
    b = by_name("cli-ci")
    assert b["rules"] == [{"flag": "--claim-eq", "kind": "eq", "claim": "repository", "values": ["ITlusions/ITL.CLI"]}]
    assert b["issuer"] == "https://token.actions.githubusercontent.com" and b["audience"] == "u:1:abc"
    assert b["targets"][0]["team"] == "ci-write-itl-cli" and not b["wildcard"]
    assert b["target"] == "Forgejo \u00b7 ITlusions/ci-write-itl-cli"


def test_multi_repo_and_org_wide_are_wildcards(world):
    multi, wide = by_name("multi-ci"), by_name("wide-ci")
    assert multi["rules"][0]["flag"] == "--claim-in" and multi["rules"][0]["values"] == ["ITlusions/a", "ITlusions/b"]
    assert multi["wildcard"] and "2 repositories" in multi["wildcard_reason"]
    assert wide["rules"] == [{"flag": "--claim-glob", "kind": "glob", "claim": "sub", "values": ["repo:ITlusions/*:*"]}]
    assert wide["wildcard"] and wide["org_wide"] and wide["targets"][0]["team"] == "ci-publishers"


def test_repo_name_wins_over_repo_names():
    rules = svc.claim_rules("forgejo-oidc", "O", "one", ["x", "y"])
    assert rules[0]["values"] == ["repo:O/one:*"]
    assert svc.claim_rules("forgejo-oidc", "O", "", ["x", "y"])[0]["flag"] == "--claim-glob-in"
    assert svc.claim_rules("github-oidc", "O", "", [])[0]["values"] == ["O"]
    assert svc.claim_rules("client-secret", "O", "r", []) == []


def test_state_follows_phase_and_deletion(monkeypatch):
    fake = FakeKube([cr("a", repo_name="r", phase="Failed"), cr("b", repo_name="r", annotations={"ci.itl.io/delete-requested": "true"}),
                     cr("c", repo_name="r", phase="")])
    monkeypatch.setattr(kube, "get_kube", lambda: fake)
    assert [b["state"] for b in svc.list_bindings()[0]] == ["Failed", "Deleting", "Pending"]


def test_bindings_for_integration(world):
    assert [b["name"] for b in svc.bindings_for_integration("cli-ci")] == ["cli-ci"]
    assert svc.bindings_for_integration("secret-ci") == []
    assert svc.bindings_for_integration("missing") == []


def test_nav_count_is_real_and_none_when_unreadable(world, monkeypatch):
    assert svc.nav_count() == 3
    assert nav_counts.count_for("identity") == 3
    world.fail = True
    assert svc.nav_count() is None
    world.fail = False
    world.crs.clear()
    assert svc.nav_count() is None


def test_unreadable_cluster_is_an_error_not_an_empty_list(world, client):
    world.fail = True
    code, page = get(client, "/manage/identity")
    assert code == 200 and "could not be read" in page and "apiserver down" in page


# -- evaluation ---------------------------------------------------------------------------------------------------


def test_glob_matching():
    assert svc.glob_match("repo:O/r:*", "repo:O/r:ref:refs/heads/main")
    assert not svc.glob_match("repo:O/r:*", "repo:O/r2:ref:x")
    assert not svc.glob_match("repo:O/r:*", "repo:O/r")
    assert svc.glob_match("repo:O/*:*", "repo:O/anything:pull_request")
    assert not svc.glob_match("a.b", "axb")


def test_sample_token_is_accepted_and_unenforced_claims_never_reject(world):
    b = by_name("cli-ci")
    claims = svc.sample_claims(b)
    claims.update(runner_environment="github-hosted", event_name="pull_request", fork=True)
    result = svc.evaluate(b, claims)
    assert result["accepted"] and result["scope"] == "write:package"
    states = {c["claim"]: c["state"] for c in result["checks"]}
    assert states["runner_environment"] == "not-enforced" and states["event_name"] == "not-enforced"
    assert states["fork pull request"] == "not-enforced"
    assert states["iss"] == states["aud"] == states["repository"] == "pass"


def test_each_enforced_check_can_reject(world):
    b = by_name("cli-ci")
    good = svc.sample_claims(b)
    for key, bad in (("iss", "https://evil.example"), ("aud", "other"), ("repository", "ITlusions/other")):
        result = svc.evaluate(b, {**good, key: bad})
        assert not result["accepted"] and key in result["verdict"], key


def test_read_audience_grants_read_scope(world):
    b = by_name("cli-ci")
    result = svc.evaluate(b, {**svc.sample_claims(b), "aud": "u:1:def"})
    assert result["accepted"] and result["scope"] == "read:package"


def test_multi_repo_in_rule_and_org_owner_rule(world):
    multi = by_name("multi-ci")
    assert svc.evaluate(multi, {**svc.sample_claims(multi), "repository": "ITlusions/b"})["accepted"]
    assert not svc.evaluate(multi, {**svc.sample_claims(multi), "repository": "ITlusions/c"})["accepted"]
    wide = by_name("wide-ci")
    ok = {**svc.sample_claims(wide), "iss": wide["issuer"], "sub": "repo:ITlusions/zzz:pull_request"}
    assert svc.evaluate(wide, ok)["accepted"]
    assert not svc.evaluate(wide, {**ok, "sub": "repo:Other/zzz:ref:x"})["accepted"]


def test_pending_audience_never_matches(monkeypatch):
    fake = FakeKube([cr("p", repo_name="r", audience="", read_audience="")])
    monkeypatch.setattr(kube, "get_kube", lambda: fake)
    b = by_name("p")
    result = svc.evaluate(b, {**svc.sample_claims(b), "aud": ""})
    assert not result["accepted"] and "no audience yet" in str(result["checks"][1]["detail"])


# -- matrix and trust ---------------------------------------------------------------------------------------------


def test_access_matrix_projects_the_bindings(world):
    matrix = svc.access_matrix(svc.list_bindings()[0])
    rows = {r["repo"]: r for r in matrix["rows"]}
    assert set(rows) == {"ITlusions/ITL.CLI", "ITlusions/a", "ITlusions/b", "ITlusions/*"}
    assert rows["ITlusions/ITL.CLI"]["cells"]["ITlusions/ci-write-itl-cli"][0] == {"access": "write", "binding": "cli-ci"}
    assert rows["ITlusions/a"]["cells"]["ITlusions/ci-read-a"][0]["access"] == "read"
    assert rows["ITlusions/*"]["wildcard"]


def test_trust_preview_is_https_only_and_marked(world, client):
    bindings = svc.list_bindings()[0]
    text = svc.authentication_configuration(bindings)
    assert "kind: AuthenticationConfiguration" in text and 'url: "https://token.actions.githubusercontent.com"' in text
    assert "urn:forgejo" in text and not text.count("url: \"urn")  # only as a comment
    assert "claims.repository in ['ITlusions/ITL.CLI', 'ITlusions/a', 'ITlusions/b']" in text
    _, page = get(client, "/manage/identity?view=trust")
    assert "Generated AuthenticationConfiguration (preview of the bindings)" in page and "Live state unknown" in page
    assert "Disabled:" in page and "CLUSTER_TRUST_ENABLED" in page
    assert svc.authentication_configuration([]).startswith("apiVersion")
    assert "jwt: []" in svc.authentication_configuration([])


# -- pages --------------------------------------------------------------------------------------------------------


def test_list_page(client):
    code, page = get(client, "/manage/identity")
    assert code == 200 and "cli-ci" in page and "Wildcard" in page and "u:1:abc" in page
    assert "secret-ci" not in page and "Showing 3 of 3 records" in page
    assert "Kubernetes and OpenBao targets are not implemented" in page
    snap.check(page, html=True)


def test_pod_filter_is_empty_with_reason(client):
    _, page = get(client, "/manage/identity?mode=pod")
    assert "Showing 0 of 3 records" in page and "Pod mode is not implemented" not in page and "not implemented" in page


def test_matrix_and_trust_pages(client):
    code, page = get(client, "/manage/identity?view=matrix")
    assert code == 200 and "ci-write-itl-cli" in page and "wildcard" in page
    snap.check(page, html=True)
    _, trust = get(client, "/manage/identity?view=trust")
    snap.check(trust, html=True)


def test_detail_tabs(client):
    code, page = get(client, "/manage/identity?binding=cli-ci")
    assert code == 200 and "--claim-eq repository=ITlusions/ITL.CLI" in page and "Not enforced" in page
    assert "Wildcard subject" not in page and 'data-confirm="cli-ci"' in page
    _, wide = get(client, "/manage/identity?binding=multi-ci")
    assert "Wildcard subject" in wide
    _, activity = get(client, "/manage/identity?binding=cli-ci&tab=activity")
    assert "Patched spec" in activity and "other-ci" not in activity and "not available" in activity
    code, missing = get(client, "/manage/identity?binding=nope")
    assert code == 200 and "No binding named nope" in missing
    snap.check(page, html=True)


def with_audiences(world, name, *, github=True, repos=None, delivery=None):
    """Give one fixture CR the status the reconciler writes: recorded audiences, a previous one, the delivery."""
    item = next(c for c in world.crs if c["metadata"]["name"] == name)
    item["spec"]["configureGithub"] = github
    if repos:
        item["spec"].pop("repoName", None)
        item["spec"]["repoNames"] = repos
    item["status"]["audiences"] = {
        "write": {"value": "u:1:abc", "since": "2026-12-06T01:00:00Z", "source": "repo scope changed",
                  "inputs": {"scope": "write:package", "claimRules": "--claim-in repository=ITlusions/a,ITlusions/b"}},
        "read": {"value": "u:1:def", "since": "2026-12-06T01:00:00Z", "source": "created"},
        "previous": {"write": {"value": "u:1:old", "retireAfter": "2026-12-13T01:00:00Z"}}}
    if delivery:
        item["status"]["delivery"] = delivery


def test_the_audience_card_shows_what_was_recorded(client, world):
    with_audiences(world, "cli-ci", delivery={"checkedAt": "2026-12-06T03:30:00Z", "repos": [
        {"repo": "ITlusions/ITL.CLI", "state": "updated", "changed": ["FORGEJO_OIDC_AUDIENCE"]}]})
    _, page = get(client, "/manage/identity?binding=cli-ci")
    assert "u:1:old" in page and "still accepted until" in page          # the previous audience and its end date
    assert "repo scope changed" in page and "--claim-in repository=ITlusions/a,ITlusions/b" in page
    assert "GitHub Actions variables" in page and "FORGEJO_OIDC_AUDIENCE" in page and "Updated" in page


def test_the_card_says_when_the_variables_were_not_checked_yet(client, world):
    with_audiences(world, "cli-ci")
    _, page = get(client, "/manage/identity?binding=cli-ci")
    assert "Not checked yet" in page


def test_without_configure_github_the_card_says_to_copy_by_hand(client, world):
    with_audiences(world, "cli-ci", github=False)
    _, page = get(client, "/manage/identity?binding=cli-ci")
    assert "copied into the repository by hand" in page and "GitHub Actions variables" not in page


def test_a_cr_without_recorded_audiences_has_no_card(client):
    _, page = get(client, "/manage/identity?binding=cli-ci")
    assert "still accepted until" not in page and "Audiences</h2>" not in page


def test_two_integrations_on_one_repo_with_configure_github_are_flagged(client, world):
    with_audiences(world, "cli-ci", repos=["ITL.CLI", "shared"])
    with_audiences(world, "multi-ci", repos=["shared", "x"])
    _, page = get(client, "/manage/identity?binding=cli-ci")
    assert "Shared repository" in page and "multi-ci" in page and "ITlusions/shared" in page
    assert svc.repo_conflicts(by_name("cli-ci")) == [{"name": "multi-ci", "repos": ["itlusions/shared"]}]


def test_no_conflict_when_one_side_does_not_write_variables(client, world):
    with_audiences(world, "cli-ci", repos=["shared"])
    with_audiences(world, "multi-ci", github=False, repos=["shared"])
    _, page = get(client, "/manage/identity?binding=cli-ci")
    assert "Shared repository" not in page


EDIT = "/manage/accounts?ns=forgejo&name=cli-ci&tab=edit"


def test_the_edit_tab_shows_everything_that_can_be_configured(client, world):
    with_audiences(world, "cli-ci")
    _, page = get(client, EDIT)
    for shown in ("authStrategy", "accessLevel", "scope", "teamName", "repoProvider", "repoOrg", "Repositories",
                  "configureGithub", "configureForgejo", "skipReadAccess", "Fixed by the integration", "forgejoUsername",
                  "u:1:old", "still accepted until"):          # the audience card is on this tab too
        assert shown in page, shown
    assert ">ITL.CLI</textarea>" in page and 'name="confirmOrgWide"' in page


def test_the_edit_tab_of_a_signed_jwt_integration_asks_for_its_certificate(client, world):
    _, page = get(client, "/manage/accounts?ns=forgejo&name=secret-ci&tab=edit")
    assert "certSecretName" not in page                                  # client-secret has no certificate
    world.crs[-1]["spec"]["authStrategy"] = "signed-jwt"
    _, page = get(client, "/manage/accounts?ns=forgejo&name=secret-ci&tab=edit")
    assert "certSecretName" in page and "certSecretKey" in page


def test_saving_new_repositories_patches_the_cr_and_explains_the_effect(client, world):
    body = ("ns=forgejo&name=cli-ci&authStrategy=github-oidc&accessLevel=write&scope=write%3Apackage"
            "&repoProvider=github&repoOrg=ITlusions&repos=ITL.CLI%0AITL.Other&configureGithub=on")
    _, page = post(client, "/manage/accounts/edit", body)
    spec = world.replaced[-1][1]["spec"]
    assert spec["repoNames"] == ["ITL.CLI", "ITL.Other"] and "repoName" not in spec
    marker = "takes effect on ci-integration-reconciler"
    assert marker in page, "no 'saved' flash on the page"
    flash = page[page.index(marker):][:1200]
    assert "A new audience is minted" in flash and "Added repositories: ITL.Other" in flash, flash
    assert any("repoNames" in entry[2] for entry in world.audit)


def test_a_refused_form_writes_nothing(client, world):
    body = "ns=forgejo&name=cli-ci&authStrategy=github-oidc&accessLevel=write&repos=&repoOrg=ITlusions"
    _, page = post(client, "/manage/accounts/edit", body)
    assert world.replaced == [] and "not saved" in page and "org-wide" in page


def test_org_wide_goes_through_with_the_confirmation(client, world):
    body = "ns=forgejo&name=cli-ci&authStrategy=github-oidc&accessLevel=write&repos=&confirmOrgWide=on"
    post(client, "/manage/accounts/edit", body)
    spec = world.replaced[-1][1]["spec"]
    assert "repoName" not in spec and "repoNames" not in spec


def test_the_iam_tab_flags_two_integrations_writing_the_same_variable(client, world):
    with_audiences(world, "cli-ci", repos=["ITL.CLI", "shared"])
    with_audiences(world, "multi-ci", repos=["shared", "x"])
    _, page = get(client, "/manage/accounts?ns=forgejo&name=cli-ci&tab=iam")
    assert "Shared repository" in page and "multi-ci" in page
    assert "Other identities on the same repositories" in page


def test_the_binding_exposes_previous_audiences_for_cluster_trust(world):
    with_audiences(world, "cli-ci")
    assert by_name("cli-ci")["audience_details"]["previous"] == [
        {"key": "write", "value": "u:1:old", "retire_after": "2026-12-13T01:00:00Z"}]


def test_test_tab_runs_the_evaluation(client):
    _, form = get(client, "/manage/identity?binding=cli-ci&tab=test")
    assert "NOT checked anywhere" in form and "Result" not in form.split("Workflow snippet")[0].split("Sample token")[1]
    _, ok = get(client, "/manage/identity?binding=cli-ci&tab=test&run=1&iss=https://token.actions.githubusercontent.com"
                        "&aud=u:1:abc&repository=ITlusions/ITL.CLI&runner_environment=github-hosted&event_name=pull_request&fork=1")
    assert "Accepted: Forgejo would issue a write:package token" in ok and "not enforced" in ok
    _, bad = get(client, "/manage/identity?binding=cli-ci&tab=test&run=1&iss=x&aud=u:1:abc&repository=ITlusions/ITL.CLI")
    assert "Rejected: iss" in bad
    assert "aud" not in svc.evaluate(by_name("cli-ci"), svc.claims_from_query(by_name("cli-ci"), {"run": "1", "iss": "x", "aud": "u:1:abc", "repository": "ITlusions/ITL.CLI"}))["verdict"]
    assert "audience=u:1:abc" in ok


# -- add ----------------------------------------------------------------------------------------------------------


def form(**kw):
    values = {"strategy": "github-oidc", "org": "ITlusions", "scope_kind": "single", "repos": "ITL.New", "access": "write"}
    values.update(kw)
    return "&".join(f"{k}={v}" for k, v in values.items()).encode()


def test_add_single_repo_creates_one_manifest_and_audits(client, world):
    code, page = post(client, "/manage/identity/add", form())
    assert code == 200 and "created binding" in page
    name, body = world.applied[0]
    assert name == "itl-new-ci" and body["spec"]["repoName"] == "ITL.New" and body["spec"]["authStrategy"] == "github-oidc"
    assert body["spec"]["repoProvider"] == "github" and body["spec"]["accessLevel"] == "write" and "repoNames" not in body["spec"]
    assert world.audit[-1][:2] == (EMAIL, "Created binding")


def test_add_wildcards_need_acknowledgement(client, world):
    _, page = post(client, "/manage/identity/add", form(scope_kind="org", name="whole-org"))
    assert "wildcard acknowledgement" in page and not world.applied
    _, page = post(client, "/manage/identity/add", form(scope_kind="org", name="whole-org", wildcard_ack="1", strategy="forgejo-oidc"))
    spec = world.applied[0][1]["spec"]
    assert "repoName" not in spec and "repoNames" not in spec and spec["repoProvider"] == "forgejo"
    _, page = post(client, "/manage/identity/add", form(scope_kind="several", repos="a,b", name="two", wildcard_ack="1"))
    assert world.applied[1][1]["spec"]["repoNames"] == ["a", "b"]


@pytest.mark.parametrize("override,message", [
    ({"org": "Evil"}, "allowedOrgs"), ({"strategy": "client-secret"}, "unknown issuer"), ({"repos": ""}, "exactly one"),
    ({"repos": "a/b"}, "invalid repository"), ({"name": "Bad_Name"}, "binding name"), ({"access": "admin"}, "read or write"),
    ({"scope_kind": "several", "repos": "a"}, "at least two"), ({"target": "x", "scope_kind": "weird"}, "pick single")])
def test_add_rejects_bad_input(client, world, override, message):
    _, page = post(client, "/manage/identity/add", form(**override))
    assert message in page and not world.applied


def test_add_existing_name_is_not_overwritten(client, world):
    _, page = post(client, "/manage/identity/add", form(repos="ITL.CLI", name="cli-ci"))
    assert "already exists" in page and not world.applied


def test_add_requires_a_manager(client, monkeypatch):
    response = client.post("/manage/identity/add", data=form(), content_type="application/x-www-form-urlencoded")
    assert response.status_code == 403


# -- revoke -------------------------------------------------------------------------------------------------------


def test_revoke_needs_the_typed_name(client, world):
    _, page = post(client, "/manage/identity/revoke", b"name=cli-ci&confirm=nope")
    assert "did not match" in page and not world.replaced
    _, page = post(client, "/manage/identity/revoke", b"name=cli-ci&confirm=cli-ci")
    name, body = world.replaced[0]
    assert name == "cli-ci" and body["metadata"]["annotations"][ciintegrations.DELETE_ANNOTATION] == "true"
    assert world.audit[-1] == (EMAIL, "Requested deletion", "cli-ci (identity binding)")


def test_revoke_refuses_non_binding_and_anonymous(client, world):
    _, page = post(client, "/manage/identity/revoke", b"name=secret-ci&confirm=secret-ci")
    assert "not an identity binding" in page and not world.replaced
    response = client.post("/manage/identity/revoke", data=b"name=cli-ci&confirm=cli-ci",
                           content_type="application/x-www-form-urlencoded")
    assert response.status_code == 403 and not world.replaced


# -- external-oidc (GitLab preset) ----------------------------------------------------------------------------------

GITLAB = "https://gitlab.example.test"


def ext_cr(name="pay-ci", *, project=("acme", "payments-lib"), oidc=None, **kw):
    item = cr(name, strategy="external-oidc", **kw)
    item["spec"].update(repoProvider="gitlab", repoOrg=project[0], repoName=project[1], org="ITlusions",
                        oidc={"issuer": GITLAB, "preset": "gitlab", **(oidc or {})})
    return item


@pytest.fixture
def ext(monkeypatch, world):
    monkeypatch.setattr(svc, "EXTERNAL_OIDC_ALLOWED_ISSUERS", (GITLAB + "/",))
    world.crs.append(ext_cr())
    return world


def test_external_rules_follow_the_preset_table(ext):
    b = by_name("pay-ci")
    assert [(r["flag"], r["claim"], r["values"]) for r in b["rules"]] == [
        ("--claim-eq", "project_path", ["acme/payments-lib"]), ("--claim-eq", "ref_protected", ["true"])]
    assert b["subject"] == "project_path = acme/payments-lib; ref_protected = true"
    assert b["external"] and not b["wildcard"] and not b["org_wide"] and b["issuer"] == GITLAB
    assert b["delivery"] == "manual" and "audience still has to be handed" in b["delivery_sentence"]
    assert b["targets"][0]["org"] == "ITlusions"  # repoOrg is the GitLab group, never a Forgejo org


def test_external_ref_patterns_and_protected_opt_out():
    one = svc.external_rules("gitlab", "a/b", True, ["main"])
    assert one[-1] == {"flag": "--claim-glob", "kind": "glob", "claim": "ref", "values": ["main"]}
    two = svc.external_rules("gitlab", "a/b", False, ["main", "release/*"])
    assert [r["claim"] for r in two] == ["project_path", "ref"] and two[-1]["flag"] == "--claim-glob-in"


def test_external_nested_group_project():
    assert svc.claim_rules("external-oidc", "acme/team", "lib", [], svc.external_config(
        {"oidc": {"issuer": GITLAB}}))[0]["values"] == ["acme/team/lib"]


def test_external_evaluate_each_rule_can_reject(ext):
    b = by_name("pay-ci")
    good = svc.sample_claims(b)
    assert svc.evaluate(b, good)["accepted"]
    for key, bad in (("iss", "https://evil.example"), ("aud", "other"), ("project_path", "acme/other"),
                     ("ref_protected", "false")):
        result = svc.evaluate(b, {**good, key: bad})
        assert not result["accepted"] and key in result["verdict"], key
    states = {c["claim"]: c["state"] for c in svc.evaluate(b, good)["checks"]}
    assert states["pipeline_source"] == states["user_login"] == "not-enforced" and states["ref"] == "not-enforced"
    # a not-enforced claim never changes the verdict
    assert svc.evaluate(b, {**good, "pipeline_source": "merge_request_event", "user_login": ""})["accepted"]


def test_external_ref_patterns_are_enforced_and_protected_off_is_reported(monkeypatch, ext):
    ext.crs.append(ext_cr("rel-ci", oidc={"refPatterns": ["main", "release/*"], "requireProtectedRef": False}))
    b = by_name("rel-ci")
    good = {**svc.sample_claims(b), "ref_protected": "false"}
    assert svc.evaluate(b, {**good, "ref": "release/1.2"})["accepted"]
    assert not svc.evaluate(b, {**good, "ref": "feature/x"})["accepted"]
    states = {c["claim"]: c["state"] for c in svc.evaluate(b, good)["checks"]}
    assert states["ref_protected"] == "not-enforced"


def test_external_incomplete_spec_accepts_nothing(ext):
    ext.crs.append(ext_cr("bad-ci", oidc={"delivery": "magic"}))
    b = by_name("bad-ci")
    assert b["config_error"] and not svc.evaluate(b, svc.sample_claims(b))["accepted"]


def test_allow_list_normalises_one_trailing_slash(ext):
    assert svc.issuer_allowed(GITLAB) and svc.issuer_allowed(GITLAB + "/") and not svc.issuer_allowed(GITLAB + "//")
    assert not svc.issuer_allowed("https://other.example") and not svc.issuer_allowed("")


def test_handover_sheet_has_the_facts_and_no_secret(ext, monkeypatch):
    monkeypatch.setattr(svc, "HOMEPAGE_URL", "https://forgejo.example.test")
    sheet = svc.handover(by_name("pay-ci"))
    assert sheet["registry"] == "forgejo.example.test" and sheet["audience"] == "u:1:abc" and sheet["issuer"] == GITLAB
    assert "project_path must be exactly acme/payments-lib" in sheet["claims"][0]
    assert "ref_protected must be true" in sheet["claims"][1] and "any ref" in sheet["claims"][2]
    snippet = sheet["snippet"]
    assert "aud: u:1:abc" in snippet and "FORGEJO_ID_TOKEN" in snippet and "NOT yet tested against a GitLab runner" in snippet
    assert "login.py" in snippet and 'registry = "forgejo.example.test"' in snippet
    assert "password" not in snippet.lower() and "secret" not in snippet.lower()
    compile(snippet.split("<<'PY'\n")[1].split("\n      PY")[0].replace("\n      ", "\n").strip(), "exchange", "exec")
    assert "handed to the external party" in sheet["delivery_sentence"]


def test_external_detail_and_test_tab(client, ext):
    _, props = get(client, "/manage/identity?binding=pay-ci")
    assert "project_path = acme/payments-lib" in props and "Delivery" in props and "Issuer not on the allow-list" not in props
    assert "Self-hosted only" not in props
    _, tab = get(client, "/manage/identity?binding=pay-ci&tab=test")
    assert "Handover sheet" in tab and "id_tokens" in tab and "u:1:abc" in tab and "Ready means the identity exists" in tab
    _, run = get(client, "/manage/identity?binding=pay-ci&tab=test&run=1&iss=" + GITLAB + "&aud=u:1:abc"
                         "&project_path=acme/payments-lib&ref_protected=true&ref=main")
    assert "Accepted: Forgejo would issue a write:package token" in run
    _, bad = get(client, "/manage/identity?binding=pay-ci&tab=test&run=1&iss=" + GITLAB + "&aud=u:1:abc"
                         "&project_path=acme/payments-lib&ref_protected=false&ref=main")
    assert "Rejected: ref_protected" in bad


def test_external_issuer_off_list_is_flagged(client, ext, monkeypatch):
    monkeypatch.setattr(svc, "EXTERNAL_OIDC_ALLOWED_ISSUERS", ("https://another.example",))
    _, page = get(client, "/manage/identity?binding=pay-ci")
    assert "Issuer not on the allow-list" in page


def test_trust_preview_uses_project_path_for_gitlab(ext):
    text = svc.authentication_configuration(svc.list_bindings()[0])
    assert f'url: "{GITLAB}"' in text and "claims.project_path in ['acme/payments-lib']" in text


def test_flyout_gates_external_on_the_allow_list(client, world, monkeypatch):
    _, off = get(client, "/manage/identity")
    assert 'value="external-oidc" disabled' in off and "allowedIssuers is empty" in off
    monkeypatch.setattr(svc, "EXTERNAL_OIDC_ALLOWED_ISSUERS", (GITLAB,))
    _, on = get(client, "/manage/identity")
    assert 'value="external-oidc" disabled' not in on and "External CI (GitLab)" in on and f"<option>{GITLAB}</option>" in on
    assert "round trip" not in on.lower()


def ext_form(**kw):
    values = {"strategy": "external-oidc", "org": "ITlusions", "issuer": GITLAB, "project": "acme/team/payments-lib"}
    values.update(kw)
    return "&".join(f"{k}={v}" for k, v in values.items()).encode()


def test_add_external_creates_one_manifest(client, world, monkeypatch):
    monkeypatch.setattr(svc, "EXTERNAL_OIDC_ALLOWED_ISSUERS", (GITLAB,))
    _, page = post(client, "/manage/identity/add", ext_form(ref_patterns="main,release/*"))
    assert "created binding" in page
    name, body = world.applied[0]
    spec = body["spec"]
    assert name == "payments-lib-ci" and spec["authStrategy"] == "external-oidc" and spec["repoProvider"] == "gitlab"
    assert spec["repoOrg"] == "acme/team" and spec["repoName"] == "payments-lib" and spec["org"] == "ITlusions"
    assert spec["oidc"] == {"issuer": GITLAB, "preset": "gitlab", "delivery": "manual", "requireProtectedRef": True,
                            "refPatterns": ["main", "release/*"]} and "repoNames" not in spec
    _, _ = post(client, "/manage/identity/add", ext_form(name="open", allow_unprotected="1"))
    assert world.applied[1][1]["spec"]["oidc"]["requireProtectedRef"] is False


@pytest.mark.parametrize("override,message", [
    ({"issuer": "https://other.example"}, "issuer not on the allow-list"), ({"issuer": "http://gitlab.example.test"}, "https URL"),
    ({"issuer": "https://u:p@gitlab.example.test"}, "https URL"), ({"project": "solo"}, "GitLab path"),
    ({"project": "a/../b"}, "GitLab path"), ({"ref_patterns": "a b/c$"}, "ref patterns"),
    ({"ref_patterns": ",".join(f"r{i}" for i in range(11))}, "at most 10"), ({"org": "Evil"}, "allowedOrgs")])
def test_add_external_rejects_bad_input(client, world, monkeypatch, override, message):
    monkeypatch.setattr(svc, "EXTERNAL_OIDC_ALLOWED_ISSUERS", (GITLAB,))
    _, page = post(client, "/manage/identity/add", ext_form(**override))
    assert message in page and not world.applied


def test_add_external_is_refused_when_the_allow_list_is_empty(client, world):
    _, page = post(client, "/manage/identity/add", ext_form())
    assert "issuer not on the allow-list" in page and not world.applied


def test_external_revoke_uses_the_existing_flow(client, ext):
    post(client, "/manage/identity/revoke", b"name=pay-ci&confirm=pay-ci")
    name, body = ext.replaced[0]
    assert name == "pay-ci" and body["metadata"]["annotations"][ciintegrations.DELETE_ANNOTATION] == "true"


def test_account_edit_locks_external_and_hides_write_back_flags(client, ext, monkeypatch):
    from base.views import accounts
    monkeypatch.setattr(ciintegrations, "CR_NAMESPACE", "forgejo")
    assert accounts._edit_context(ext.crs[-1]["spec"])["strategies"] == ["external-oidc"]
    assert "external-oidc" not in accounts.EDITABLE_STRATEGIES
    body = b"ns=forgejo&name=pay-ci&authStrategy=client-secret&scope=write:package&accessLevel=write"
    _, page = post(client, "/manage/accounts/edit", body)
    assert "cannot be switched" in page and not ext.replaced
    _, edit = get(client, "/manage/accounts?ns=forgejo&name=pay-ci&tab=edit")
    assert "do not apply to external-oidc" in edit and 'name="configureGithub"' not in edit
    body = b"ns=forgejo&name=pay-ci&authStrategy=external-oidc&scope=write:package&accessLevel=write"
    post(client, "/manage/accounts/edit", body)
    spec = ext.replaced[0][1]["spec"]
    assert "configureGithub" not in spec and "configureForgejo" not in spec and spec["oidc"]["issuer"] == GITLAB

def test_external_team_name_matches_the_reconciler_rule():
    names = [svc.external_team_name("write", g, "api") for g in ("acme", "other", "acme/team")]
    assert len(set(names)) == 3 and all(len(n) <= 30 and n.startswith("ci-write-api-") for n in names)
    assert svc.external_team_name("write", "a", "b-c") != svc.external_team_name("write", "a-b", "c")
    long = svc.external_team_name("write", "acme/team", "A.Very_Long.Project-Name-That-Overflows")
    assert len(long) <= 30 and long == long.lower() and not long.endswith("-")
    import hashlib
    assert svc.external_team_name("read", "acme", "api") == "ci-read-api-" + hashlib.sha256(b"acme/api").hexdigest()[:6]


def test_external_target_and_matrix_are_per_project(ext):
    b = by_name("pay-ci")
    team = svc.external_team_name("write", "acme", "payments-lib")
    assert b["targets"] == [{"org": "ITlusions", "team": team, "access": "write", "repo": "payments-lib", "note": ""}]
    assert b["target"] == f"Forgejo \u00b7 ITlusions/{team}"
    row = {r["repo"]: r for r in svc.access_matrix(svc.list_bindings()[0])["rows"]}["ITlusions/payments-lib"]
    assert not row["wildcard"] and row["cells"][f"ITlusions/{team}"] == [{"access": "write", "binding": "pay-ci"}]
    assert team in svc.handover(b)["access"]


def test_add_external_preview_shows_the_team_and_creates_nothing(client, world, monkeypatch):
    monkeypatch.setattr(svc, "EXTERNAL_OIDC_ALLOWED_ISSUERS", (GITLAB,))
    _, page = post(client, "/manage/identity/add", ext_form(project="acme/api", preview="1"))
    team = svc.external_team_name("write", "acme", "api")
    assert f"ITlusions/{team}" in page and "nothing created" in page and not world.applied
    _, page = post(client, "/manage/identity/add", ext_form(project="acme/api"))
    assert world.applied and team in world.audit[-1][2]