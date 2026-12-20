"""authStrategy "static": a Forgejo token for the bot, written to an Argo CD repository Secret.

The reconciler script reads its settings and mounted secrets at import, so it is loaded with those faked
(same approach as test_audience_rotation.py). kubectl and the Forgejo API are in-memory fakes.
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
    "GITHUB_TOKEN_SECRET_NAME": "gh-token",
}
TOKEN_VALUE = "f3c9-static-token-value-for-tests"


@pytest.fixture
def rec(monkeypatch):
    for key, value in ENV.items():
        monkeypatch.setenv(key, value)
    real_open = builtins.open
    monkeypatch.setattr(builtins, "open", lambda path, *a, **k: io.StringIO("x")
                        if str(path).startswith("/var/run/secrets/") else real_open(path, *a, **k))
    spec = importlib.util.spec_from_file_location("static_credential_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(builtins, "open", real_open)
    monkeypatch.setattr(module, "read_secret_key", lambda name, namespace, key: "fake")
    monkeypatch.setattr(module, "ensure_gh", lambda: None)
    return module


def make_spec(rec, access_level="read", scope="read:package"):
    return rec.IntegrationSpec(
        client_id="argocd-chart-read", username="argocd-chart-read-bot", org="ITlusions", team="ci-readers",
        access_level=access_level, scope=scope, repo_provider="github", repo_org="ITlusions",
        repo_name="ITL.Website", repo_names=None, skip_read_access=False, configure_github=False,
        configure_forgejo=False, signed_jwt_cert_secret_name=None, signed_jwt_cert_secret_key="tls.crt",
        cr_name="argocd-chart-read", static_secret_namespace="argocd",
        static_secret_name="argocd-repo-charts", static_repo_url="oci://git.itlusions.com/itlusions/charts",
    )


@pytest.mark.parametrize("access_level,scope", [("read", "read:package"), ("write", "write:package")])
def test_scope_follows_access_level(rec, access_level, scope):
    assert rec.static_token_scope(access_level, scope) == scope


@pytest.mark.parametrize("access_level,scope", [("read", "write:package"), ("write", "read:package")])
def test_mismatched_scope_is_rejected(rec, access_level, scope):
    with pytest.raises(RuntimeError, match="needs spec.scope"):
        rec.static_token_scope(access_level, scope)


def test_unknown_access_level_is_rejected(rec):
    with pytest.raises(RuntimeError, match="accessLevel must be read or write"):
        rec.static_token_scope("admin", "read:package")


def test_repo_url_loses_oci_prefix(rec):
    assert rec.argocd_repo_url("oci://git.itlusions.com/itlusions/charts") == "git.itlusions.com/itlusions/charts"
    assert rec.argocd_repo_url("git.itlusions.com/itlusions/charts") == "git.itlusions.com/itlusions/charts"


def test_existing_secret_keeps_its_token(rec, monkeypatch):
    calls = []
    monkeypatch.setattr(rec, "_exists", lambda kind, name, namespace: True)
    monkeypatch.setattr(rec, "http", lambda *a, **k: calls.append((a, k)) or (200, {"sha1": "new"}))
    monkeypatch.setattr(rec, "kubectl", lambda *a, **k: calls.append(("kubectl", a)) or "")
    message = rec.ensure_static_token_secret(make_spec(rec))
    assert calls == []  # no token minted, nothing applied
    assert "token kept" in message


def test_missing_secret_mints_token_and_writes_argocd_secret(rec, monkeypatch):
    http_calls, applied = [], []
    monkeypatch.setattr(rec, "_exists", lambda kind, name, namespace: False)

    def fake_http(method, url, **kwargs):
        http_calls.append((method, url, kwargs))
        return 201, {"sha1": TOKEN_VALUE, "name": "argocd-static-argocd-chart-read"}

    def fake_kubectl(*args, input=None):
        applied.append((args, input))
        return ""

    monkeypatch.setattr(rec, "http", fake_http)
    monkeypatch.setattr(rec, "kubectl", fake_kubectl)

    message = rec.ensure_static_token_secret(make_spec(rec))

    assert http_calls[0][0] == "DELETE"  # any stale token with this name is revoked first
    assert http_calls[0][1].endswith("/tokens/argocd-static-argocd-chart-read?sudo=argocd-chart-read-bot")
    method, url, kwargs = http_calls[1]
    assert method == "POST"
    assert url.endswith("/api/v1/users/argocd-chart-read-bot/tokens?sudo=argocd-chart-read-bot")
    assert kwargs["body"] == {"name": "argocd-static-argocd-chart-read", "scopes": ["read:package"]}

    (args, payload), = applied
    assert args == ("apply", "-f", "-")
    secret = json.loads(payload)
    assert secret["metadata"]["name"] == "argocd-repo-charts"
    assert secret["metadata"]["namespace"] == "argocd"
    assert secret["metadata"]["labels"]["argocd.argoproj.io/secret-type"] == "repository"
    assert secret["stringData"] == {
        "type": "helm", "name": "argocd-chart-read", "url": "git.itlusions.com/itlusions/charts",
        "enableOCI": "true", "username": "argocd-chart-read-bot", "password": TOKEN_VALUE,
    }
    assert TOKEN_VALUE not in message  # the status message never carries the token


def test_static_strategy_needs_a_single_repo(rec):
    spec = make_spec(rec)
    spec.repo_name = None
    spec.repo_names = ["ITL.Website", "other"]
    with pytest.raises(RuntimeError, match="requires a single spec.repoName"):
        rec.StaticTokenStrategy().provision(spec)


def test_static_strategy_is_registered(rec):
    assert "static" in rec.STRATEGIES
