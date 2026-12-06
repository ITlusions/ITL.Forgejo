import htmlcmp
import legacy
import pytest

from base import layout, portal
from base.app import create_app
from base.services import audit, credentials, github

from .test_public import FakeHandler

EMAIL = {"X-Auth-Request-Email": "manager@example.test"}
FORM = {"Content-Type": "application/x-www-form-urlencoded"}


@pytest.fixture
def client():
    return create_app(validate=False).test_client()


def stub_both(monkeypatch, configured, org_ids=None):
    mod = legacy.load()
    ids = org_ids or {}
    for target in (mod,):
        monkeypatch.setattr(target, "github_app_configured", lambda: configured)
        monkeypatch.setattr(target, "read_credential", lambda key: {"app_id": " 6078637 "}.get(key))
        monkeypatch.setattr(target, "resolve_org_ids", lambda orgs: ids)
        monkeypatch.setattr(target, "read_managers", lambda: ["manager@example.test"])
    monkeypatch.setattr(credentials, "github_app_configured", lambda: configured)
    monkeypatch.setattr(credentials, "read_credential", lambda key: {"app_id": " 6078637 "}.get(key))
    monkeypatch.setattr(layout, "github_app_configured", lambda: configured)
    monkeypatch.setattr(layout, "resolve_org_ids", lambda orgs: ids)
    monkeypatch.setattr(portal, "read_managers", lambda: ["manager@example.test"])
    return mod


def legacy_get(mod, path):
    handler = FakeHandler(path)
    handler.do_GET()
    return handler.out


@pytest.mark.parametrize("configured", [False, True])
@pytest.mark.parametrize("query", ["", "?step=create", "?step=other", "?step=create&x=1"])
@pytest.mark.parametrize("org_ids", [{}, {"ITlusions": 123}])
def test_setup_matches_legacy(client, monkeypatch, configured, query, org_ids):
    mod = stub_both(monkeypatch, configured, org_ids)
    status, expected = legacy_get(mod, "/setup" + query)
    response = client.get("/setup" + query, headers=EMAIL)
    actual = response.get_data(as_text=True)
    assert response.status_code == status == 200
    assert htmlcmp.same(expected, actual), htmlcmp.first_difference(expected, actual)


def test_setup_requires_identity(client, monkeypatch):
    stub_both(monkeypatch, False)
    assert client.get("/setup").status_code == 403


def test_setup_refuses_non_manager(client, monkeypatch):
    stub_both(monkeypatch, False)
    monkeypatch.setattr(portal, "read_managers", lambda: ["someone@else.nl"])
    assert client.get("/setup", headers=EMAIL).status_code == 403


def test_import_stores_credentials_and_audits(client, monkeypatch):
    stub_both(monkeypatch, False)
    stored, audited = [], []
    monkeypatch.setattr(github, "store_app_credentials", stored.append)
    monkeypatch.setattr(audit, "append_audit", lambda *args: audited.append(args))
    form = "app_id=1&client_id=c&client_secret=s&webhook_secret=w&slug=my-app&pem=-----BEGIN+KEY-----"
    response = client.post("/setup/import", data=form, headers={**EMAIL, **FORM})
    assert response.status_code == 200
    assert stored == [{"app_id": "1", "client_id": "c", "client_secret": "s", "webhook_secret": "w",
                       "slug": "my-app", "pem": "-----BEGIN KEY-----"}]
    assert audited == [("manager@example.test", "Imported App credentials", "my-app (1)")]
    body = response.get_data(as_text=True)
    assert "Credentials imported" in body
    assert "https://github.com/apps/my-app/installations/new" in body


def test_import_page_matches_legacy(client, monkeypatch):
    mod = stub_both(monkeypatch, False)
    monkeypatch.setattr(github, "store_app_credentials", lambda creds: None)
    monkeypatch.setattr(audit, "append_audit", lambda *args: None)
    form = "app_id=1&client_id=c&client_secret=s&webhook_secret=w&slug=my-app&pem=KEY"
    fields = dict(p.split("=") for p in form.split("&"))
    monkeypatch.setattr(mod, "store_app_credentials", lambda creds: None)
    monkeypatch.setattr(mod, "append_audit", lambda *args: None)
    handler = FakeHandler("/setup/import")
    handler._read_form = lambda: fields
    handler._handle_setup_import()
    expected = handler.out[1]
    actual = client.post("/setup/import", data=form, headers={**EMAIL, **FORM}).get_data(as_text=True)
    assert htmlcmp.same(expected, actual), htmlcmp.first_difference(expected, actual)


def test_import_reports_missing_fields(client, monkeypatch):
    stub_both(monkeypatch, False)
    response = client.post("/setup/import", data="app_id=1&slug=+", headers={**EMAIL, **FORM})
    assert response.status_code == 400
    assert response.get_data(as_text=True) == (
        "missing required field(s): client_id, client_secret, webhook_secret, slug, pem")


def test_import_when_configured_shows_setup(client, monkeypatch):
    stub_both(monkeypatch, True)
    response = client.post("/setup/import", data="", headers={**EMAIL, **FORM})
    assert response.status_code == 200
    assert "Already set up" in response.get_data(as_text=True)


CONVERSION = {"id": 42, "name": "itl-ci", "client_id": "c", "client_secret": "s", "webhook_secret": "w",
              "pem": "KEY", "slug": "itl-ci"}


def test_callback_without_code(client):
    response = client.get("/github-app-callback")
    assert response.status_code == 400
    assert response.get_data(as_text=True).startswith("missing ?code=")


def test_callback_creates_app_and_matches_legacy(client, monkeypatch):
    mod = stub_both(monkeypatch, False)
    for target in (mod, github):
        monkeypatch.setattr(target, "exchange_manifest_code", lambda code: dict(CONVERSION))
        monkeypatch.setattr(target, "store_app_credentials", lambda creds: None)
    monkeypatch.setattr(mod, "append_audit", lambda *args: None)
    monkeypatch.setattr(audit, "append_audit", lambda *args: None)
    status, expected = legacy_get(mod, "/github-app-callback?code=abc123")
    response = client.get("/github-app-callback?code=abc123")
    actual = response.get_data(as_text=True)
    assert response.status_code == status == 200
    assert htmlcmp.same(expected, actual), htmlcmp.first_difference(expected, actual)


def test_callback_is_not_manager_gated_and_audits_fallback_actor(client, monkeypatch):
    stub_both(monkeypatch, False)
    audited = []
    monkeypatch.setattr(github, "exchange_manifest_code", lambda code: dict(CONVERSION))
    monkeypatch.setattr(github, "store_app_credentials", lambda creds: None)
    monkeypatch.setattr(audit, "append_audit", lambda *args: audited.append(args))
    assert client.get("/github-app-callback?code=abc").status_code == 200
    assert audited == [("setup wizard", "Created GitHub App", "itl-ci (42)")]


def test_callback_github_rejection_is_502(client, monkeypatch):
    import io
    import urllib.error

    def reject(code):
        raise urllib.error.HTTPError("u", 422, "bad", {}, io.BytesIO(b"nope"))
    monkeypatch.setattr(github, "exchange_manifest_code", reject)
    response = client.get("/github-app-callback?code=abc")
    assert (response.status_code, response.get_data(as_text=True)) == (
        502, "GitHub rejected the code exchange: HTTP 422 nope")


def test_callback_failure_is_500(client, monkeypatch):
    def boom(code):
        raise RuntimeError("down")
    monkeypatch.setattr(github, "exchange_manifest_code", boom)
    response = client.get("/github-app-callback?code=abc")
    assert (response.status_code, response.get_data(as_text=True)) == (500, "failed: down")


def test_app_remove_deletes_secret_and_flashes(client, monkeypatch):
    stub_both(monkeypatch, True)
    monkeypatch.setitem(portal.PAGES, "overview", ("Overview", lambda identity, query: "<p>overview body</p>"))
    audited, deleted = [], []
    monkeypatch.setattr(audit, "append_audit", lambda *args: audited.append(args))
    monkeypatch.setattr(github, "delete_app_credentials", lambda: deleted.append(True) or True)
    response = client.post("/manage/app/remove", headers=EMAIL)
    body = response.get_data(as_text=True)
    assert response.status_code == 200
    assert "removed the App&#x27;s stored credentials" in body
    assert "overview body" in body
    assert audited == [("manager@example.test", "Removed App configuration", "creds")]
    assert deleted == [True]


def test_app_remove_requires_manager(client, monkeypatch):
    stub_both(monkeypatch, True)
    assert client.post("/manage/app/remove").status_code == 403






def test_app_remove_says_so_when_there_was_nothing_to_delete(client, monkeypatch):
    stub_both(monkeypatch, True)
    monkeypatch.setitem(portal.PAGES, "overview", ("Overview", lambda identity, query: "<p>overview body</p>"))
    monkeypatch.setattr(audit, "append_audit", lambda *args: None)
    monkeypatch.setattr(github, "delete_app_credentials", lambda: False)
    body = client.post("/manage/app/remove", headers=EMAIL).get_data(as_text=True)
    assert "no stored App credentials to remove" in body


def test_app_remove_shows_the_error_instead_of_a_500(client, monkeypatch):
    stub_both(monkeypatch, True)
    monkeypatch.setitem(portal.PAGES, "overview", ("Overview", lambda identity, query: "<p>overview body</p>"))
    monkeypatch.setattr(audit, "append_audit", lambda *args: None)

    def boom():
        raise RuntimeError("forbidden")

    monkeypatch.setattr(github, "delete_app_credentials", boom)
    response = client.post("/manage/app/remove", headers=EMAIL)
    assert response.status_code == 200
    assert "could not remove the App" in response.get_data(as_text=True)
