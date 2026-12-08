"""configureGithub authenticating as a GitHub App instead of with a PAT.

The reconciler script reads settings and mounted secrets at import, so it is loaded with those faked
(same approach as test_audience_variables.py). GitHub itself is an in-memory fake; the JWT signature
is checked for real against the key's public half when the openssl CLI is available.
"""

import base64
import builtins
import importlib.util
import io
import json
import shutil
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


@pytest.fixture
def rec(monkeypatch):
    for key, value in ENV.items():
        monkeypatch.setenv(key, value)
    real_open = builtins.open
    monkeypatch.setattr(builtins, "open", lambda path, *a, **k: io.StringIO("x")
                        if str(path).startswith("/var/run/secrets/") else real_open(path, *a, **k))
    spec = importlib.util.spec_from_file_location("github_app_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(builtins, "open", real_open)
    module._APP_TOKENS.clear()
    return module


def fake_github(rec, monkeypatch, secrets):
    calls = []
    monkeypatch.setattr(rec, "read_secret_key", lambda name, namespace, key: secrets[(name, key)])
    monkeypatch.setattr(rec, "_github_app_jwt", lambda app_id, pem: f"jwt-for-{app_id}")

    def api(method, path, bearer):
        calls.append((method, path, bearer))
        if path == "/orgs/ITlusions/installation":
            return {"id": 4242}
        if path == "/app/installations/4242/access_tokens":
            return {"token": "ghs_installation_token"}
        raise AssertionError(f"unexpected GitHub call {method} {path}")

    monkeypatch.setattr(rec, "_github_api", api)
    return calls


APP_SECRETS = {("gh-app", "app_id"): "123\n", ("gh-app", "pem"): "PEM"}


def test_app_token_is_minted_from_the_installation(rec, monkeypatch):
    monkeypatch.setattr(rec, "GITHUB_APP_SECRET_NAME", "gh-app")
    calls = fake_github(rec, monkeypatch, APP_SECRETS)
    assert rec.github_token("ITlusions") == "ghs_installation_token"
    assert calls == [("GET", "/orgs/ITlusions/installation", "jwt-for-123"),
                     ("POST", "/app/installations/4242/access_tokens", "jwt-for-123")]


def test_app_token_is_cached_for_the_run(rec, monkeypatch):
    monkeypatch.setattr(rec, "GITHUB_APP_SECRET_NAME", "gh-app")
    calls = fake_github(rec, monkeypatch, APP_SECRETS)
    rec.github_token("ITlusions")
    rec.github_token("ITlusions")
    assert len(calls) == 2


def test_the_app_wins_over_the_pat_when_both_are_set(rec, monkeypatch):
    monkeypatch.setattr(rec, "GITHUB_APP_SECRET_NAME", "gh-app")
    monkeypatch.setattr(rec, "GITHUB_TOKEN_SECRET_NAME", "gh-token")
    fake_github(rec, monkeypatch, {**APP_SECRETS, ("gh-token", "token"): "ghp_pat"})
    assert rec.github_token("ITlusions") == "ghs_installation_token"


def test_the_pat_is_used_when_no_app_is_configured(rec, monkeypatch):
    monkeypatch.setattr(rec, "GITHUB_APP_SECRET_NAME", "")
    monkeypatch.setattr(rec, "GITHUB_TOKEN_SECRET_NAME", "gh-token")
    calls = fake_github(rec, monkeypatch, {("gh-token", "token"): "ghp_pat"})
    assert rec.github_token("ITlusions") == "ghp_pat"
    assert calls == []


def test_neither_configured_names_both_settings(rec, monkeypatch):
    monkeypatch.setattr(rec, "GITHUB_APP_SECRET_NAME", "")
    monkeypatch.setattr(rec, "GITHUB_TOKEN_SECRET_NAME", "")
    with pytest.raises(RuntimeError, match="GITHUB_TOKEN_SECRET_NAME") as error:
        rec.github_token("ITlusions")
    assert "githubAppSecretName" in str(error.value)


def test_an_app_needs_the_org_to_find_its_installation(rec, monkeypatch):
    monkeypatch.setattr(rec, "GITHUB_APP_SECRET_NAME", "gh-app")
    with pytest.raises(RuntimeError, match="org"):
        rec.github_token("")


def test_gh_env_carries_the_app_token(rec, monkeypatch):
    monkeypatch.setattr(rec, "GITHUB_APP_SECRET_NAME", "gh-app")
    fake_github(rec, monkeypatch, APP_SECRETS)
    monkeypatch.setattr(rec, "ensure_gh", lambda: None)
    assert rec._gh_env("ITlusions")["GH_TOKEN"] == "ghs_installation_token"


def test_a_failed_installation_lookup_surfaces_the_http_error(rec, monkeypatch):
    monkeypatch.setattr(rec, "GITHUB_APP_SECRET_NAME", "gh-app")
    monkeypatch.setattr(rec, "read_secret_key", lambda name, namespace, key: "1")
    monkeypatch.setattr(rec, "_github_app_jwt", lambda app_id, pem: "jwt")

    def api(method, path, bearer):
        raise RuntimeError(f"GitHub {method} {path} -> HTTP 404: Not Found")

    monkeypatch.setattr(rec, "_github_api", api)
    with pytest.raises(RuntimeError, match="HTTP 404"):
        rec.github_token("ITlusions")


@pytest.mark.skipif(not shutil.which("openssl"), reason="needs the openssl CLI")
def test_the_jwt_is_a_valid_rs256_token_for_the_app(rec):
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding, rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()).decode()
    token = rec._github_app_jwt("123", pem)
    header, payload, signature = token.split(".")

    def decode(part):
        return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))

    assert json.loads(decode(header)) == {"alg": "RS256", "typ": "JWT"}
    claims = json.loads(decode(payload))
    assert claims["iss"] == "123"
    assert 0 < claims["exp"] - claims["iat"] <= 600  # GitHub accepts at most 10 minutes
    key.public_key().verify(decode(signature), f"{header}.{payload}".encode(), padding.PKCS1v15(), hashes.SHA256())


@pytest.mark.skipif(not shutil.which("openssl"), reason="needs the openssl CLI")
def test_the_private_key_file_is_removed_after_signing(rec, tmp_path, monkeypatch):
    import tempfile

    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    pem = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
    rec._github_app_jwt("1", pem)
    assert list(tmp_path.iterdir()) == []
