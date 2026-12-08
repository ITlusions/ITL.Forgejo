"""The reconciler's github-oidc round trip: Forgejo audiences written back as GitHub Actions variables.

The reconciler is a stand-alone script that reads its settings and mounted secrets at import, so it is
loaded here with those files faked. `gh` and `kubectl` are replaced by in-memory fakes.
"""

import builtins
import importlib.util
import io
import os
import subprocess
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
    "GITHUB_TOKEN_SECRET_NAME": "gh-token",
}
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
    spec = importlib.util.spec_from_file_location("reconcile_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(builtins, "open", real_open)
    monkeypatch.setattr(module, "read_secret_key", lambda name, namespace, key: "ghp_fake_token")
    return module


class FakeGh:
    """In-memory GitHub variables behind `gh variable get|set`."""

    def __init__(self, existing=None, fail_get=None):
        self.variables = dict(existing or {})
        self.calls = []
        self.fail_get = fail_get

    def run(self, command, **kwargs):
        self.calls.append(command)
        assert command[:2] == ["gh", "variable"], command
        verb, name, repo = command[2], command[3], command[command.index("--repo") + 1]
        key = (repo, name)
        if verb == "get":
            if self.fail_get:
                return subprocess.CompletedProcess(command, 1, "", self.fail_get)
            if key not in self.variables:
                return subprocess.CompletedProcess(command, 1, "", "HTTP 404: Not Found")
            return subprocess.CompletedProcess(command, 0, self.variables[key] + "\n", "")
        if verb == "set":
            self.variables[key] = command[command.index("--body") + 1]
            return subprocess.CompletedProcess(command, 0, "", "")
        raise AssertionError(command)

    def sets(self):
        return [c for c in self.calls if c[2] == "set"]


@pytest.fixture
def gh(rec, monkeypatch):
    fake = FakeGh()
    monkeypatch.setattr(rec.subprocess, "run", fake.run)
    return fake


def make_spec(rec, **overrides):
    values = {
        "client_id": "itl-forgejo-ci", "username": "itl-forgejo-ci-bot", "org": "ITlusions", "team": "ci-publishers",
        "access_level": "write", "scope": "write:package", "repo_provider": "github", "repo_org": "ITlusions",
        "repo_name": "ITL.Forgejo", "repo_names": None, "skip_read_access": False, "configure_github": True,
        "configure_forgejo": False, "signed_jwt_cert_secret_name": None, "signed_jwt_cert_secret_key": "tls.crt",
    }
    values.update(overrides)
    return rec.IntegrationSpec(**values)


def test_sets_write_and_read_audience_when_missing(rec, gh):
    message = rec.ensure_github_audience_variables(make_spec(rec), WRITE_AUDIENCE, READ_AUDIENCE)
    assert gh.variables == {
        ("ITlusions/ITL.Forgejo", "FORGEJO_OIDC_AUDIENCE"): WRITE_AUDIENCE,
        ("ITlusions/ITL.Forgejo", "FORGEJO_OIDC_READ_AUDIENCE"): READ_AUDIENCE,
    }
    assert "FORGEJO_OIDC_AUDIENCE, FORGEJO_OIDC_READ_AUDIENCE" in message


def test_skips_the_write_when_the_value_is_already_right(rec, gh):
    gh.variables[("ITlusions/ITL.Forgejo", "FORGEJO_OIDC_AUDIENCE")] = WRITE_AUDIENCE
    gh.variables[("ITlusions/ITL.Forgejo", "FORGEJO_OIDC_READ_AUDIENCE")] = READ_AUDIENCE
    message = rec.ensure_github_audience_variables(make_spec(rec), WRITE_AUDIENCE, READ_AUDIENCE)
    assert gh.sets() == []
    assert "up to date" in message


def test_repairs_a_variable_someone_changed(rec, gh):
    gh.variables[("ITlusions/ITL.Forgejo", "FORGEJO_OIDC_AUDIENCE")] = "u:28:stale"
    rec.ensure_github_audience_variables(make_spec(rec), WRITE_AUDIENCE, None)
    assert gh.variables[("ITlusions/ITL.Forgejo", "FORGEJO_OIDC_AUDIENCE")] == WRITE_AUDIENCE
    assert len(gh.sets()) == 1


def test_no_read_variable_when_read_access_is_skipped(rec, gh):
    rec.ensure_github_audience_variables(make_spec(rec, skip_read_access=True), WRITE_AUDIENCE, None)
    assert [name for (_, name) in gh.variables] == ["FORGEJO_OIDC_AUDIENCE"]


def test_multi_repo_integration_writes_every_repo(rec, gh):
    spec = make_spec(rec, repo_name=None, repo_names=["A", "B"])
    rec.ensure_github_audience_variables(spec, WRITE_AUDIENCE, None)
    assert {repo for (repo, _) in gh.variables} == {"ITlusions/A", "ITlusions/B"}


def test_org_wide_integration_writes_nothing_and_says_so(rec, gh):
    spec = make_spec(rec, repo_name=None, repo_names=None)
    message = rec.ensure_github_audience_variables(spec, WRITE_AUDIENCE, None)
    assert gh.calls == []
    assert "organization variable" in message


def test_a_bad_token_is_an_error_not_a_missing_variable(rec, monkeypatch):
    fake = FakeGh(fail_get="HTTP 401: Bad credentials")
    monkeypatch.setattr(rec.subprocess, "run", fake.run)
    with pytest.raises(RuntimeError, match="Bad credentials"):
        rec.ensure_github_audience_variables(make_spec(rec), WRITE_AUDIENCE, None)
    assert fake.sets() == []


@pytest.mark.parametrize("stderr", [
    "variable FORGEJO_OIDC_AUDIENCE was not found",  # what the gh CLI really prints
    "HTTP 404: Not Found (https://api.github.com/repos/o/r/actions/variables/X)",
])
def test_a_missing_variable_means_not_set_yet_in_either_gh_wording(rec, monkeypatch, stderr):
    created = []

    def run(command, **kwargs):
        if command[2] == "get":
            return subprocess.CompletedProcess(command, 1, "", stderr)
        created.append(command[3])
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(rec.subprocess, "run", run)
    rec.ensure_github_audience_variables(make_spec(rec), WRITE_AUDIENCE, None)
    assert created == ["FORGEJO_OIDC_AUDIENCE"]


@pytest.mark.parametrize("stderr", ["HTTP 403: Resource not accessible by integration", "HTTP 401: Bad credentials"])
def test_other_get_failures_are_not_mistaken_for_missing(rec, monkeypatch, stderr):
    monkeypatch.setattr(rec.subprocess, "run",
                        lambda command, **kwargs: subprocess.CompletedProcess(command, 1, "", stderr))
    with pytest.raises(RuntimeError, match="failed"):
        rec.ensure_github_audience_variables(make_spec(rec), WRITE_AUDIENCE, None)


def test_failing_set_is_reported(rec, monkeypatch):
    def run(command, **kwargs):
        if command[2] == "get":
            return subprocess.CompletedProcess(command, 1, "", "HTTP 404: Not Found")
        return subprocess.CompletedProcess(command, 1, "", "HTTP 403: Resource not accessible")

    monkeypatch.setattr(rec.subprocess, "run", run)
    with pytest.raises(RuntimeError, match="Resource not accessible"):
        rec.ensure_github_audience_variables(make_spec(rec), WRITE_AUDIENCE, None)


def test_requires_a_configured_token_secret(rec, monkeypatch):
    monkeypatch.setattr(rec, "GITHUB_TOKEN_SECRET_NAME", "")
    with pytest.raises(RuntimeError, match="GITHUB_TOKEN_SECRET_NAME"):
        rec.ensure_github_audience_variables(make_spec(rec), WRITE_AUDIENCE, None)


def stub_provisioning(rec, monkeypatch):
    monkeypatch.setattr(rec, "ensure_bot_account", lambda username: "bot ok")
    monkeypatch.setattr(rec, "ensure_repo_access", lambda spec, username: ["access ok"])
    monkeypatch.setattr(
        rec, "ensure_oidc_authorized_integration",
        lambda client_id, username, scope, issuer, claims:
        (READ_AUDIENCE if client_id.endswith("-read") else WRITE_AUDIENCE, f"integration {client_id}"),
    )


def test_github_oidc_provision_hands_the_audiences_back(rec, gh, monkeypatch):
    stub_provisioning(rec, monkeypatch)
    steps, audience, read_audience = rec.GithubOidcStrategy().provision(make_spec(rec))
    assert (audience, read_audience) == (WRITE_AUDIENCE, READ_AUDIENCE)
    assert gh.variables[("ITlusions/ITL.Forgejo", "FORGEJO_OIDC_AUDIENCE")] == WRITE_AUDIENCE
    assert steps[-1].startswith("GitHub variables ")


def test_github_oidc_without_configure_github_does_not_touch_github(rec, gh, monkeypatch):
    stub_provisioning(rec, monkeypatch)
    rec.GithubOidcStrategy().provision(make_spec(rec, configure_github=False))
    assert gh.calls == []


def test_forgejo_oidc_still_rejects_configure_github(rec, monkeypatch):
    stub_provisioning(rec, monkeypatch)
    spec = make_spec(rec, repo_provider="forgejo")
    with pytest.raises(RuntimeError, match="no effect"):
        rec.ForgejoOidcStrategy().provision(spec)


def test_configure_forgejo_is_still_rejected_for_github_oidc(rec, monkeypatch):
    stub_provisioning(rec, monkeypatch)
    with pytest.raises(RuntimeError, match="no effect"):
        rec.GithubOidcStrategy().provision(make_spec(rec, configure_github=False, configure_forgejo=True))


def test_repo_provider_must_be_github(rec, monkeypatch):
    stub_provisioning(rec, monkeypatch)
    with pytest.raises(RuntimeError, match="requires repoProvider"):
        rec.GithubOidcStrategy().provision(make_spec(rec, repo_provider="forgejo"))


def test_environment_not_leaked_into_other_tests():
    assert os.environ.get("ADMIN_SECRET_NAME") != "admin"
