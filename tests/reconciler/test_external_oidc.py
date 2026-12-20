"""authStrategy external-oidc (GitLab preset) in the reconciler.

Same loading approach as test_audience_variables.py: the script reads its settings and mounted
secrets at import, so it is loaded with those faked. kubectl and the Forgejo CLI are in-memory fakes.
"""

import builtins
import importlib.util
import io
import json
from pathlib import Path

import pytest

SCRIPT = (
    Path(__file__).resolve().parents[2]
    / "charts" / "itl-forgejo" / "scripts" / "ci-integrations" / "crd-path" / "reconcile_ci_integrations.py"
)
ENV = {
    "CR_NAMESPACE": "forgejo", "FORGEJO_NAMESPACE": "forgejo", "FORGEJO_RELEASE_NAME": "forgejo",
    "KEYCLOAK_NAMESPACE": "keycloak", "KEYCLOAK_CR_NAME": "kc", "KEYCLOAK_REALM": "realm",
    "KEYCLOAK_URL": "https://sts.example.test", "ADMIN_SECRET_NAME": "admin",
}
ISSUER = "https://gitlab.example.test"
WRITE_AUDIENCE = "u:28:write-aaaa"
READ_AUDIENCE = "u:28:read-bbbb"


@pytest.fixture
def rec(monkeypatch):
    for key, value in ENV.items():
        monkeypatch.setenv(key, value)
    real_open = builtins.open

    def fake_open(path, *args, **kwargs):
        if str(path).startswith("/var/run/secrets/"):
            return io.StringIO("x")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", fake_open)
    spec = importlib.util.spec_from_file_location("reconcile_external_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(builtins, "open", real_open)
    monkeypatch.setattr(module, "EXTERNAL_OIDC_ALLOWED_ISSUERS", ISSUER)
    return module


class FakeCluster:
    """ConfigMaps in memory plus a recording fake of `forgejo admin user create-authorized-integration`."""

    def __init__(self, rec, monkeypatch):
        self.configmaps = {}
        self.kubectl_calls = []
        self.forgejo_calls = []
        monkeypatch.setattr(rec, "kubectl", self.kubectl)
        monkeypatch.setattr(rec, "_exists", lambda kind, name, namespace: (kind, name) in self.configmaps)
        monkeypatch.setattr(rec, "forgejo_exec", self.forgejo_exec)
        monkeypatch.setattr(rec, "ensure_bot_account", lambda username: "bot ok")
        monkeypatch.setattr(rec, "ensure_repo_access", self.ensure_repo_access)
        self.access_specs = []

    def ensure_repo_access(self, spec, username):
        self.access_specs.append(spec)
        return ["access ok"]

    def kubectl(self, *args, input=None):
        self.kubectl_calls.append(args)
        if args[:2] == ("create", "configmap"):
            data = dict(a[len("--from-literal="):].split("=", 1) for a in args if a.startswith("--from-literal="))
            self.configmaps[("configmap", args[2])] = data
            return ""
        if args[:2] == ("get", "configmap"):
            return json.dumps({"data": self.configmaps[("configmap", args[2])]})
        raise AssertionError(args)

    def forgejo_exec(self, *args):
        self.forgejo_calls.append(args)
        suffix = "read" if "read:package" in args else "write"
        return json.dumps({"audience": f"u:28:{suffix}-{len(self.forgejo_calls)}"})

    def rules(self, call):
        """The (flag, value) claim rules of one create-authorized-integration call."""
        flags = ("--claim-eq", "--claim-glob", "--claim-in", "--claim-glob-in")
        return [(a, call[i + 1]) for i, a in enumerate(call) if a in flags]


@pytest.fixture
def cluster(rec, monkeypatch):
    return FakeCluster(rec, monkeypatch)


def make_spec(rec, **overrides):
    values = {
        "client_id": "acme-payments", "username": "acme-payments-bot", "org": "ITlusions", "team": "ci-publishers",
        "access_level": "write", "scope": "write:package", "repo_provider": "gitlab", "repo_org": "acme",
        "repo_name": "payments-lib", "repo_names": None, "skip_read_access": False, "configure_github": False,
        "configure_forgejo": False, "signed_jwt_cert_secret_name": None, "signed_jwt_cert_secret_key": "tls.crt",
        "oidc_issuer": ISSUER,
    }
    values.update(overrides)
    return rec.IntegrationSpec(**values)


def provision(rec, **overrides):
    return rec.ExternalOidcStrategy().provision(make_spec(rec, **overrides))


def test_strategy_is_registered(rec):
    assert isinstance(rec.STRATEGIES["external-oidc"], rec.ExternalOidcStrategy)
    assert set(rec.STRATEGIES) == {
        "client-secret", "signed-jwt", "static", "github-oidc", "forgejo-oidc", "external-oidc",
    }


def test_default_rules_are_project_and_protected_ref(rec, cluster):
    _steps, audience, read_audience = provision(rec)
    write_call =cluster.forgejo_calls[0]
    assert cluster.rules(write_call) == [
        ("--claim-eq", "project_path=acme/payments-lib"),
        ("--claim-eq", "ref_protected=true"),
    ]
    assert write_call[write_call.index("--issuer") + 1] == ISSUER
    assert write_call[write_call.index("--scope") + 1] == "write:package"
    assert audience.startswith("u:28:write") and read_audience.startswith("u:28:read")


def test_read_companion_has_same_rules_but_read_scope(rec, cluster):
    provision(rec)
    write_call, read_call = cluster.forgejo_calls
    assert read_call[read_call.index("--scope") + 1] == "read:package"
    assert cluster.rules(read_call) == cluster.rules(write_call)


def test_skip_read_access_creates_no_companion(rec, cluster):
    _, _, read_audience = provision(rec, skip_read_access=True)
    assert read_audience is None and len(cluster.forgejo_calls) == 1


def test_protected_ref_rule_can_be_turned_off(rec, cluster):
    provision(rec, oidc_require_protected_ref=False)
    assert cluster.rules(cluster.forgejo_calls[0]) == [("--claim-eq", "project_path=acme/payments-lib")]


def test_single_ref_pattern_uses_claim_glob(rec, cluster):
    provision(rec, oidc_ref_patterns=["release/*"])
    assert ("--claim-glob", "ref=release/*") in cluster.rules(cluster.forgejo_calls[0])


def test_several_ref_patterns_are_one_or_rule_never_widened(rec, cluster):
    provision(rec, oidc_ref_patterns=["v*", "main", "main"])
    rules = cluster.rules(cluster.forgejo_calls[0])
    assert ("--claim-glob-in", "ref=main,v*") in rules
    # The project and protected-ref rules stay as separate AND rules next to the OR rule.
    assert rules[:2] == [("--claim-eq", "project_path=acme/payments-lib"), ("--claim-eq", "ref_protected=true")]
    assert len(rules) == 3


def test_nested_group_project_path(rec, cluster):
    provision(rec, repo_org="acme/team/sub")
    assert ("--claim-eq", "project_path=acme/team/sub/payments-lib") in cluster.rules(cluster.forgejo_calls[0])


def test_forgejo_access_is_created_in_the_forgejo_org_not_the_gitlab_group(rec, cluster):
    provision(rec, repo_org="acme/team")
    assert cluster.access_specs[0].repo_org == "ITlusions"


def fake_forgejo_http(rec, monkeypatch):
    teams, repos = {}, []

    def http(method, url, token=None, body=None, form=False, auth=None):
        if method == "GET" and "/teams?" in url:
            return 200, [{"name": n, "id": i} for n, i in teams.items()]
        if method == "POST" and url.endswith("/teams"):
            teams[body["name"]] = len(teams) + 1
            return 201, {"id": teams[body["name"]]}
        if "/repos/" in url:
            repos.append(url.split("/repos/")[1])
        return 200, None

    monkeypatch.setattr(rec, "http", http)
    return teams, repos


def test_same_named_projects_in_different_groups_get_different_teams(rec, monkeypatch):
    teams, repos = fake_forgejo_http(rec, monkeypatch)
    for group in ("acme", "other", "acme/team"):
        strategy = rec.ExternalOidcStrategy()
        spec = strategy._access_spec(make_spec(rec, repo_org=group, repo_name="api"))
        rec.ensure_repo_access(spec, "bot")
    assert len(teams) == 3
    assert all(len(name) <= 30 and name.startswith("ci-write-api-") for name in teams)
    assert set(repos) == {"ITlusions/api"}  # the Forgejo repo is still named by the project


def test_external_team_name_rule_is_stable_and_bounded(rec):
    assert rec.external_team_name("write", "acme", "api") == rec.external_team_name("write", "acme", "api")
    name = rec.external_team_name("write", "acme/team", "A.Very_Long.Project-Name-That-Overflows")
    assert len(name) <= 30 and name == name.lower() and not name.endswith("-")
    assert rec.external_team_name("read", "acme", "api") != rec.external_team_name("write", "acme", "api")


def test_github_team_name_is_unchanged(rec, monkeypatch):
    teams, _ = fake_forgejo_http(rec, monkeypatch)
    rec.ensure_repo_access(make_spec(rec, repo_provider="github", repo_org="ITlusions", repo_name="api"), "bot")
    assert list(teams) == ["ci-write-api"]


def test_issuer_with_trailing_slash_matches_and_is_sent_without_it(rec, cluster):
    provision(rec, oidc_issuer=ISSUER + "/")
    call = cluster.forgejo_calls[0]
    assert call[call.index("--issuer") + 1] == ISSUER


def test_allow_list_entry_with_trailing_slash_matches(rec, cluster, monkeypatch):
    monkeypatch.setattr(rec, "EXTERNAL_OIDC_ALLOWED_ISSUERS", "https://other.example.test, " + ISSUER + "/")
    provision(rec)
    assert len(cluster.forgejo_calls) == 2


@pytest.mark.parametrize("allowed", ["", "https://other.example.test", "https://gitlab.example.test.evil.test"])
def test_issuer_not_on_allow_list_is_refused_before_anything_changes(rec, cluster, monkeypatch, allowed):
    monkeypatch.setattr(rec, "EXTERNAL_OIDC_ALLOWED_ISSUERS", allowed)
    monkeypatch.setattr(rec, "ensure_bot_account", lambda username: pytest.fail("bot account touched"))
    with pytest.raises(RuntimeError, match="^issuer not on the allow-list$"):
        provision(rec)
    assert cluster.forgejo_calls == [] and cluster.kubectl_calls == []


def test_refusal_becomes_a_failed_phase_with_that_message(rec, cluster, monkeypatch):
    monkeypatch.setattr(rec, "EXTERNAL_OIDC_ALLOWED_ISSUERS", "")
    patched = []
    monkeypatch.setattr(rec, "patch_status", lambda name, phase, message, **kw: patched.append((name, phase, message)))
    cr = {"metadata": {"name": "acme"}, "spec": {
        "clientId": "acme-payments", "forgejoUsername": "bot", "org": "ITlusions", "repoProvider": "gitlab",
        "repoOrg": "acme", "repoName": "payments-lib", "authStrategy": "external-oidc",
        "oidc": {"issuer": ISSUER}}}
    monkeypatch.setattr(rec, "kubectl", lambda *a, **k: json.dumps({"items": [cr]}))
    with pytest.raises(SystemExit):
        rec.main()
    assert patched == [("acme", "Failed", "issuer not on the allow-list")]


@pytest.mark.parametrize("overrides, message", [
    ({"oidc_issuer": "http://gitlab.example.test"}, "https:// URL"),
    ({"oidc_issuer": None}, "requires spec.oidc.issuer"),
    ({"repo_provider": "github"}, "requires repoProvider: gitlab"),
    ({"repo_name": None, "repo_names": ["a", "b"]}, "exactly one project"),
    ({"repo_name": None}, "exactly one project"),
    ({"repo_name": "a b"}, "may only contain"),
    ({"repo_org": "acme//x"}, "may only contain"),
    ({"oidc_ref_patterns": ["a,b"]}, "refPatterns"),
    ({"oidc_ref_patterns": ["x" * 129]}, "refPatterns"),
    ({"oidc_ref_patterns": ["a"] * 11}, "refPatterns"),
    ({"oidc_preset": "jenkins"}, "unknown spec.oidc.preset"),
    ({"configure_github": True}, "no effect"),
])
def test_invalid_specs_are_refused(rec, cluster, monkeypatch, overrides, message):
    if (overrides.get("oidc_issuer") or "").startswith("http://"):
        monkeypatch.setattr(rec, "EXTERNAL_OIDC_ALLOWED_ISSUERS", "http://gitlab.example.test")
    with pytest.raises(RuntimeError, match=message):
        provision(rec, **overrides)
    assert cluster.forgejo_calls == []


def test_a_malformed_issuer_on_the_allow_list_is_still_refused(rec, cluster, monkeypatch):
    monkeypatch.setattr(rec, "EXTERNAL_OIDC_ALLOWED_ISSUERS", "https://user@gitlab.example.test")
    with pytest.raises(RuntimeError, match="https:// URL"):
        provision(rec, oidc_issuer="https://user@gitlab.example.test")


def test_second_pass_with_same_rules_reuses_the_audience(rec, cluster):
    provision(rec)
    first_calls = len(cluster.forgejo_calls)
    _, audience, read_audience = provision(rec)
    assert len(cluster.forgejo_calls) == first_calls
    assert audience.startswith("u:28:write") and read_audience.startswith("u:28:read")


def test_reordered_patterns_are_not_a_rule_change(rec, cluster):
    provision(rec, oidc_ref_patterns=["main", "v*"])
    provision(rec, oidc_ref_patterns=["v*", "main"])
    assert len(cluster.forgejo_calls) == 2


@pytest.mark.parametrize("change", [
    {"oidc_ref_patterns": ["main"]},
    {"oidc_require_protected_ref": False},
    {"repo_name": "other-lib"},
])
def test_rule_change_is_refused_instead_of_minting_a_new_audience(rec, cluster, change):
    provision(rec)
    with pytest.raises(RuntimeError, match="would|repo scope changed") as info:
        provision(rec, **change)
    assert "delete ConfigMap" in str(info.value) and "NEW audience" in str(info.value)
    assert len(cluster.forgejo_calls) == 2  # only the first pass created anything


def test_issuer_change_is_refused_too(rec, cluster, monkeypatch):
    monkeypatch.setattr(rec, "EXTERNAL_OIDC_ALLOWED_ISSUERS", ISSUER + ",https://gitlab2.example.test")
    provision(rec)
    with pytest.raises(RuntimeError, match="NEW audience"):
        provision(rec, oidc_issuer="https://gitlab2.example.test")
    assert len(cluster.forgejo_calls) == 2


def test_nothing_secret_is_created_or_printed(rec, cluster):
    steps = provision(rec)[0]
    everything = str([steps, cluster.kubectl_calls, cluster.forgejo_calls, cluster.configmaps])
    assert "secret" not in everything.lower().replace("write:package", "")
    assert all(call[:2] == ("create", "configmap") for call in cluster.kubectl_calls)
    assert set(cluster.configmaps) == {
        ("configmap", "ciintegration-acme-payments-oidc-audience"),
        ("configmap", "ciintegration-acme-payments-read-oidc-audience"),
    }


def test_existing_strategies_keep_their_rules_and_signatures(rec, cluster):
    rules = [("--claim-eq", "repository=ITlusions/x")]
    assert rec._claim_rules_signature(rules) == json.dumps(rules, sort_keys=True)
    spec = make_spec(rec, repo_provider="github", repo_org="ITlusions", repo_name="x")
    assert rec.GithubOidcStrategy()._issuer_and_claims(spec) == (
        "https://token.actions.githubusercontent.com", rules)
    assert rec.GithubOidcStrategy.bind_issuer is False


def test_manual_delivery_message_says_audience_still_has_to_be_handed_over(rec, cluster):
    steps = provision(rec)[0]
    assert "still has to be handed to the external party" in steps[-1]


def test_delivery_goes_through_one_function_and_unknown_modes_are_refused(rec, cluster, monkeypatch):
    seen = []
    monkeypatch.setitem(rec.AUDIENCE_DELIVERY, "manual", lambda spec, a, r: seen.append((a, r)) or "custom")
    steps, audience, read_audience = provision(rec)
    assert seen == [(audience, read_audience)] and steps[-1] == "custom"
    with pytest.raises(RuntimeError, match="unknown spec.oidc.delivery"):
        provision(rec, oidc_delivery="gitlab-api")


def test_manual_delivery_calls_no_external_api(rec, cluster, monkeypatch):
    monkeypatch.setattr(rec.subprocess, "run", lambda *a, **k: pytest.fail("subprocess"))
    monkeypatch.setattr(rec.urllib.request, "urlopen", lambda *a, **k: pytest.fail("network"))
    provision(rec)


def test_reconcile_reads_spec_oidc_into_the_strategy(rec, cluster, monkeypatch):
    patched = []
    monkeypatch.setattr(rec, "patch_status", lambda name, phase, message, **kw: patched.append((phase, kw)))
    cr = {"metadata": {"name": "acme"}, "spec": {
        "clientId": "acme-payments", "forgejoUsername": "bot", "org": "ITlusions", "repoProvider": "gitlab",
        "repoOrg": "acme", "repoName": "payments-lib", "authStrategy": "external-oidc",
        "oidc": {"issuer": ISSUER, "requireProtectedRef": False, "refPatterns": ["main"]}}}
    rec.reconcile(cr)
    assert cluster.rules(cluster.forgejo_calls[0]) == [
        ("--claim-eq", "project_path=acme/payments-lib"), ("--claim-glob", "ref=main")]
    phase, kw = patched[0]
    assert phase == "Ready" and kw["audience"] and kw["read_audience"]
