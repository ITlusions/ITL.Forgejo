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
