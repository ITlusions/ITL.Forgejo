"""Landing page, sign-in redirect and the setup wizard inside the portal shell."""

import pytest
from snapshots import Snapshots

from base.services import audit, credentials, github, nav_counts
from base.views import setup

snap = Snapshots("startdash")
HEADERS = {"X-Auth-Request-Email": "manager@example.test"}
FORM = {"Content-Type": "application/x-www-form-urlencoded"}
PEM = "-----BEGIN RSA PRIVATE KEY-----\nTOPSECRETKEYBODY\n-----END RSA PRIVATE KEY-----\n"
MISSING_KEY = "/nonexistent-dir/missing.pem"
IMPORT_FIELDS ="app_id=1&client_id=c&client_secret=s&webhook_secret=w&slug=my-app"


# landing

def test_landing_has_three_steps_without_runners(plain_client):
    body = plain_client.get("/").get_data(as_text=True)
    assert "Three steps, one of them yours" in body and "Runners pick up jobs" not in body
    assert 'href="/manage">Manage</a>' in body and "Open portal" not in body
    assert "Set up GitHub App" in body


@pytest.mark.parametrize("count", [None, 0])
def test_landing_hides_the_runner_step_without_runners(plain_client, count):
    nav_counts.register_provider("runners", lambda: count)
    assert "Runners pick up jobs" not in plain_client.get("/").get_data(as_text=True)


def test_landing_shows_the_runner_step_when_runners_exist(plain_client):
    nav_counts.register_provider("runners", lambda: 2)
    body = plain_client.get("/").get_data(as_text=True)
    assert "Four steps, one of them yours" in body and "Runners pick up jobs with OIDC identities" in body
    assert "steps-4" in body and "Runners and identities are managed in the same place." in body


def test_landing_digests(plain_client):
    snap.check(plain_client.get("/").get_data(as_text=True), html=True)
    nav_counts.register_provider("runners", lambda: 3)
    snap.check(plain_client.get("/").get_data(as_text=True), html=True)


# sign-in

def test_login_redirect_text_and_preview_link(plain_client):
    body = plain_client.get("/login-redirect?rd=%2Fmanage").get_data(as_text=True)
    assert "Redirecting to Keycloak." in body and "in a moment" not in body
    assert 'href="/login-redirect?preview=not-authorized">Preview the not-authorized state</a>' in body
    assert "setTimeout" in body  # the real redirect still happens


def test_not_authorized_preview_shows_no_account_data(plain_client):
    response = plain_client.get("/login-redirect?preview=not-authorized", headers=HEADERS)
    body = response.get_data(as_text=True)
    assert response.status_code == 200 and "Not authorized" in body
    assert "manager@example.test" not in body and "setTimeout" not in body


def test_sign_in_digests(plain_client):
    snap.check(plain_client.get("/login-redirect?rd=%2Fmanage").get_data(as_text=True), html=True)
    snap.check(plain_client.get("/login-redirect?preview=not-authorized").get_data(as_text=True), html=True)


# setup wizard

def test_step_one_is_inside_the_portal_shell(plain_client):
    body = plain_client.get("/setup", headers=HEADERS).get_data(as_text=True)
    assert 'class="sidebar"' in body and 'id="bellBtn"' in body and 'id="topSearch"' in body
    assert "Step 1 of 3" in body and "What gets created" in body
    assert 'href="/setup?step=create"' in body and ">Cancel</a>" in body


def test_step_one_lists_the_real_manifest_permissions(plain_client):
    body = plain_client.get("/setup", headers=HEADERS).get_data(as_text=True)
    for permission in github.github_app_manifest()["default_permissions"].items():
        assert f"{permission[0]}: {permission[1]}" in body
    assert "administration" not in body  # the portal never asks GitHub for write or admin rights


def test_manifest_requests_exactly_what_the_app_is_used_for():
    permissions = github.github_app_manifest()["default_permissions"]
    assert permissions == {"metadata": "read", "members": "read", "contents": "read",
                           "actions_variables": "write"}
    # the only write permission is the one the reconciler needs; everything else stays read
    assert [name for name, level in permissions.items() if level != "read"] == ["actions_variables"]


def test_manifest_description_does_not_claim_the_app_is_read_only():
    description = github.github_app_manifest()["description"]
    assert "actions_variables" in description
    assert "never calls the GitHub API with write access" not in description


def test_step_one_has_three_bullets_in_the_created_card(plain_client):
    body = plain_client.get("/setup", headers=HEADERS).get_data(as_text=True)
    card = body.split("What gets created")[1].split("Permissions requested")[0]
    assert card.count("<li>") == 3


def test_step_two_prefers_the_pod_file_and_marks_paste_as_fallback(plain_client, monkeypatch, tmp_path):
    monkeypatch.setattr(setup, "APP_KEY_FILE", MISSING_KEY)
    body = plain_client.get("/setup?step=create", headers=HEADERS).get_data(as_text=True)
    assert "Step 2 of 3" in body and 'name="installation_id"' not in body and "Installation ID:" not in body
    assert "Private key: file on the pod (default)" in body and MISSING_KEY in body
    assert "No key file yet" in body
    fallback = body.split('class="fallback"')[1]
    assert "Fallback: paste the private key in the browser" in fallback and "Less safe." in fallback
    assert 'name="pem"' in fallback and "required" not in fallback.split("</details>")[0]
    for field in ("app_id", "client_id", "webhook_secret"):
        assert f'name="{field}"' in body


def test_step_two_reports_a_usable_key_file_without_showing_it(plain_client, monkeypatch, tmp_path):
    key = tmp_path / "key.pem"
    key.write_text(PEM)
    monkeypatch.setattr(setup, "APP_KEY_FILE", str(key))
    body = plain_client.get("/setup?step=create", headers=HEADERS).get_data(as_text=True)
    assert "Key file found" in body and "TOPSECRETKEYBODY" not in body


@pytest.mark.parametrize("content", ["hello, not a key", "x" * (setup.KEY_FILE_MAX_BYTES + 1)])
def test_step_two_ignores_files_that_are_not_a_key(plain_client, monkeypatch, tmp_path, content):
    key = tmp_path / "junk"
    key.write_text(content)
    monkeypatch.setattr(setup, "APP_KEY_FILE", str(key))
    assert setup.read_key_file() is None
    assert "No key file yet" in plain_client.get("/setup?step=create", headers=HEADERS).get_data(as_text=True)


def import_with(plain_client, monkeypatch, fields, stored, audited):
    monkeypatch.setattr(github, "store_app_credentials", stored.append)
    monkeypatch.setattr(audit, "append_audit", lambda *args: audited.append(args))
    monkeypatch.setattr(github, "install_url_for_org", lambda *a, **k: "https://github.example/install")
    return plain_client.post("/setup/import", data=fields, headers={**HEADERS, **FORM})


def test_import_reads_the_key_from_the_pod_file_and_removes_it(plain_client, monkeypatch, tmp_path):
    key = tmp_path / "key.pem"
    key.write_text(PEM)
    monkeypatch.setattr(setup, "APP_KEY_FILE", str(key))
    stored, audited = [], []
    response = import_with(plain_client, monkeypatch, IMPORT_FIELDS, stored, audited)
    body = response.get_data(as_text=True)
    assert response.status_code == 200 and "Credentials imported" in body and "Step 3 of 3" in body
    assert stored == [{"app_id": "1", "client_id": "c", "client_secret": "s", "webhook_secret": "w",
                       "slug": "my-app", "pem": PEM.strip()}]
    assert audited == [("manager@example.test", "Imported App credentials", "my-app (1) (key from pod file)")]
    assert not key.exists() and "the file was removed" in body
    assert "TOPSECRETKEYBODY" not in body
    assert 'href="/manage/overview">Go to resource</a>' in body


def test_a_pasted_key_wins_and_leaves_the_pod_file_alone(plain_client, monkeypatch, tmp_path):
    key = tmp_path / "key.pem"
    key.write_text(PEM)
    monkeypatch.setattr(setup, "APP_KEY_FILE", str(key))
    stored, audited = [], []
    import_with(plain_client, monkeypatch, IMPORT_FIELDS + "&pem=-----BEGIN+PASTED-----%0Akey%0A-----END+PASTED-----", stored, audited)
    assert stored[0]["pem"].startswith("-----BEGIN PASTED-----")
    assert audited[0][2] == "my-app (1)" and key.exists()


def test_import_without_any_key_is_refused_naming_the_field(plain_client, monkeypatch, tmp_path):
    monkeypatch.setattr(setup, "APP_KEY_FILE", MISSING_KEY)
    stored = []
    response = import_with(plain_client, monkeypatch, IMPORT_FIELDS, stored, [])
    assert (response.status_code, response.get_data(as_text=True)) == (400, "missing required field(s): pem")
    assert stored == []


def test_import_with_an_unusable_file_is_refused(plain_client, monkeypatch, tmp_path):
    key = tmp_path / "junk"
    key.write_text("not a key")
    monkeypatch.setattr(setup, "APP_KEY_FILE", str(key))
    response = import_with(plain_client, monkeypatch, IMPORT_FIELDS, [], [])
    assert response.status_code == 400 and key.exists()


def test_import_is_manager_only(plain_client):
    assert plain_client.post("/setup/import", data=IMPORT_FIELDS, headers=FORM).status_code == 403


def test_configured_app_shows_step_three_with_go_to_resource(plain_client, monkeypatch):
    monkeypatch.setattr(credentials, "github_app_configured", lambda: True)
    monkeypatch.setattr(credentials, "read_credential", lambda key: "42" if key == "app_id" else None)
    body = plain_client.get("/setup", headers=HEADERS).get_data(as_text=True)
    assert "Already set up" in body and "Step 3 of 3" in body
    assert 'href="/manage/overview">Go to resource</a>' in body


def conversion():
    return {"id": 42, "name": "itl-ci", "client_id": "c", "client_secret": "s", "webhook_secret": "w", "pem": "KEY", "slug": "itl-ci"}


def test_callback_uses_the_portal_shell_only_with_an_identity(plain_client, monkeypatch):
    monkeypatch.setattr(github, "exchange_manifest_code", lambda code: conversion())
    monkeypatch.setattr(github, "store_app_credentials", lambda creds: None)
    monkeypatch.setattr(audit, "append_audit", lambda *args: None)
    anonymous = plain_client.get("/github-app-callback?code=abc").get_data(as_text=True)
    signed_in = plain_client.get("/github-app-callback?code=abc", headers=HEADERS).get_data(as_text=True)
    assert 'class="sidebar"' not in anonymous and 'class="sidebar"' in signed_in
    for body in (anonymous, signed_in):
        assert "App created" in body and "Step 3 of 3" in body and "Go to resource" in body


def test_setup_digests(plain_client, monkeypatch, tmp_path):
    monkeypatch.setattr(setup, "APP_KEY_FILE", MISSING_KEY)
    for path in ("/setup", "/setup?step=create"):
        snap.check(plain_client.get(path, headers=HEADERS).get_data(as_text=True), html=True)
