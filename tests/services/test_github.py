import time

import jwt as pyjwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from base.config.settings import CREDENTIALS_SECRET_NAME, RELEASE_NAMESPACE
from base.services import github


def _keypair():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()).decode()
    return pem, key.public_key()


def test_app_jwt_signature_and_claims(monkeypatch):
    pem, public_key = _keypair()
    creds = {"app_id": " 12345\n", "pem": pem}
    monkeypatch.setattr(github, "read_credential", lambda name: creds.get(name))
    before = int(time.time())
    token = github.app_jwt()
    assert pyjwt.get_unverified_header(token) == {"alg": "RS256", "typ": "JWT"}
    claims = pyjwt.decode(token, public_key, algorithms=["RS256"])
    assert claims["iss"] == "12345"
    assert before - 60 <= claims["iat"] <= int(time.time()) - 60
    assert claims["exp"] - claims["iat"] == 360


def test_app_jwt_rejects_wrong_key(monkeypatch):
    pem, _ = _keypair()
    _, other_public = _keypair()
    monkeypatch.setattr(github, "read_credential", lambda name: {"app_id": "1", "pem": pem}.get(name))
    try:
        pyjwt.decode(github.app_jwt(), other_public, algorithms=["RS256"])
    except pyjwt.InvalidSignatureError:
        return
    raise AssertionError("signature should not verify with another key")


def test_store_and_delete_app_credentials(fake_kube):
    github.store_app_credentials({"app_id": 7, "client_id": "c", "client_secret": "s",
                                  "webhook_secret": "w", "pem": "PEM", "slug": "my-app"})
    secret = fake_kube.secrets[(RELEASE_NAMESPACE, CREDENTIALS_SECRET_NAME)]
    assert secret["type"] == "Opaque" and secret["stringData"]["app_id"] == "7"
    assert set(secret["stringData"]) == {"app_id", "client_id", "client_secret", "webhook_secret", "pem", "slug"}
    assert github.delete_app_credentials() is True
    assert github.delete_app_credentials() is False  # idempotent, like --ignore-not-found
    assert fake_kube.secrets == {}


def test_delete_app_credentials_propagates_api_errors(fake_kube):
    fake_kube.fail_with["delete_secret"] = RuntimeError("forbidden")
    try:
        github.delete_app_credentials()
    except RuntimeError:
        return
    raise AssertionError("expected the API error to surface")
