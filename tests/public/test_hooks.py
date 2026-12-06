import hashlib
import hmac
import json

import pytest

from base.app import create_app
from base.services import credentials, github

SECRET = "s3cret"
HOOK_URL = "/github-webhook"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(credentials, "github_app_configured", lambda: True)
    monkeypatch.setattr(credentials, "read_credential", lambda key: SECRET + "\n" if key == "webhook_secret" else None)
    return create_app(validate=False).test_client()


def post(client, payload, event="repository", secret=SECRET, signature=None, raw=None):
    body = raw if raw is not None else json.dumps(payload).encode()
    if signature is None:
        signature = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    headers = {"X-Hub-Signature-256": signature, "X-GitHub-Event": event}
    return client.post(HOOK_URL, data=body, headers=headers)


def created(owner="ITlusions", name="ITL.Docs", **flags):
    return {"action": "created", "repository": {"name": name, "owner": {"login": owner}, **flags}}


def test_unconfigured_app_is_503(monkeypatch):
    monkeypatch.setattr(credentials, "github_app_configured", lambda: False)
    response = create_app(validate=False).test_client().post(HOOK_URL, data=b"{}")
    assert (response.status_code, response.get_data(as_text=True)) == (
        503, "GitHub App not configured yet - visit /setup first")


def test_invalid_signature_is_401(client):
    response = post(client, created(), signature="sha256=deadbeef")
    assert (response.status_code, response.get_data(as_text=True)) == (401, "invalid signature")


def test_missing_and_non_ascii_signature_are_401(client):
    assert post(client, created(), signature="").status_code == 401
    assert post(client, created(), signature="sha256=\u00e9").status_code == 401


def test_wrong_secret_is_401(client):
    assert post(client, created(), secret="other").status_code == 401


def test_other_event_is_ignored(client):
    response = post(client, created(), event="push")
    assert (response.status_code, response.get_data(as_text=True)) == (
        200, "ignored: event='push', only 'repository' is handled")


def test_invalid_json_is_400(client):
    response = post(client, None, raw=b"not json")
    assert (response.status_code, response.get_data(as_text=True)) == (400, "invalid JSON body")


def test_other_action_is_ignored(client):
    payload = created()
    payload["action"] = "deleted"
    response = post(client, payload)
    assert response.get_data(as_text=True) == "ignored: action='deleted', only 'created' is handled"
    assert response.status_code == 200


def test_foreign_owner_is_ignored(client):
    response = post(client, created(owner="someone"))
    assert response.get_data(as_text=True) == "ignored: owner 'someone' not in ALLOWED_ORGS ['ITlusions']"


def test_fork_and_archived_are_ignored(client):
    assert post(client, created(fork=True)).get_data(as_text=True) == "ignored: fork"
    assert post(client, created(archived=True)).get_data(as_text=True) == "ignored: archived"


def test_created_repo_is_provisioned_with_201(client, monkeypatch):
    calls = []
    monkeypatch.setattr(github, "provision_repo", lambda owner, name: calls.append((owner, name)) or (True, "created x"))
    response = post(client, created())
    assert (response.status_code, response.get_data(as_text=True)) == (201, "created x")
    assert calls == [("ITlusions", "ITL.Docs")]


def test_existing_integration_is_200(client, monkeypatch):
    monkeypatch.setattr(github, "provision_repo", lambda owner, name: (False, "already exists"))
    response = post(client, created())
    assert (response.status_code, response.get_data(as_text=True)) == (200, "already exists")


def test_provision_failure_is_500(client, monkeypatch):
    def boom(owner, name):
        raise RuntimeError("kubectl exploded")
    monkeypatch.setattr(github, "provision_repo", boom)
    response = post(client, created())
    assert (response.status_code, response.get_data(as_text=True)) == (500, "failed: kubectl exploded")


def test_webhook_rejects_get(client):
    assert client.get(HOOK_URL).status_code == 404
