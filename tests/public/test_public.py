import json
import re

import htmlcmp
import legacy
import pytest

from base import layout
from base.app import create_app
from base.config import settings
from base.services import credentials


@pytest.fixture
def client():
    return create_app(validate=False).test_client()


def test_healthz(client):
    response = client.get("/healthz")
    assert (response.status_code, response.get_data(as_text=True)) == (200, "ok")


@pytest.mark.parametrize("path", ["/nope", "/manage/nope", "/favicon.ico", "/setup/import-x"])
def test_unknown_get_is_plain_404(client, path):
    response = client.get(path)
    assert (response.status_code, response.get_data(as_text=True)) == (404, "not found")
    assert response.mimetype == "text/plain"


@pytest.mark.parametrize("method,path", [("post", "/healthz"), ("post", "/"), ("get", "/setup/import"),
                                         ("post", "/nope"), ("get", "/manage/app/remove")])
def test_wrong_method_is_plain_404(client, method, path):
    response = getattr(client, method)(path)
    assert (response.status_code, response.get_data(as_text=True)) == (404, "not found")


def test_favicon_headers_and_bytes(client):
    response = client.get("/favicon.png")
    assert response.status_code == 200
    assert response.mimetype == "image/png"
    assert response.headers["Cache-Control"] == "public, max-age=86400"
    assert response.data[:8] == b"\x89PNG\r\n\x1a\n"


@pytest.mark.parametrize("path", ["/pwa-icon-192.png", "/pwa-icon-512.png", "/pwa-icon-maskable-512.png"])
def test_pwa_icons(client, path):
    response = client.get(path)
    assert response.status_code == 200
    assert response.mimetype == "image/png"
    assert response.headers["Cache-Control"] == "public, max-age=3600"
    assert response.data[:4] == b"\x89PNG"


def test_pwa_manifest_matches_legacy(client):
    response = client.get("/manifest.webmanifest")
    assert response.status_code == 200
    assert response.mimetype == "application/manifest+json"
    assert response.headers["Cache-Control"] == "public, max-age=3600"
    assert response.get_data(as_text=True) == json.dumps(legacy.load().PWA_MANIFEST, indent=2)


def test_missing_image_is_404(client, monkeypatch, tmp_path):
    from base.views import public
    monkeypatch.setattr(public, "IMAGE_DIR", tmp_path)
    assert client.get("/favicon.png").status_code == 404
    assert client.get("/pwa-icon-192.png").get_data(as_text=True) == "not found"


_fake_class = None


def FakeHandler(path, headers=None):
    """A legacy Handler that records its response instead of writing to a socket."""
    global _fake_class
    if _fake_class is None:
        class Fake(legacy.load().Handler):
            def __init__(self, path, headers):
                self.path = path
                self.headers = headers or {"X-Auth-Request-Email": "manager@example.test"}
                self.out = None

            def _respond(self, status, message, content_type="text/plain"):
                self.out = (status, message)
        _fake_class = Fake
    return _fake_class(path, headers)

def legacy_get(path, monkeypatch, configured):
    mod = legacy.load()
    monkeypatch.setattr(mod, "github_app_configured", lambda: configured)
    monkeypatch.setattr(mod, "read_credential", lambda key: {"app_id": "6078637"}.get(key))
    monkeypatch.setattr(mod, "resolve_org_ids", lambda orgs: {})
    monkeypatch.setattr(mod, "read_managers", lambda: ["manager@example.test"])
    handler = FakeHandler(path)
    handler.do_GET()
    return handler.out


def stub_new(monkeypatch, configured):
    monkeypatch.setattr(credentials, "github_app_configured", lambda: configured)
    monkeypatch.setattr(credentials, "read_credential", lambda key: {"app_id": "6078637"}.get(key))
    monkeypatch.setattr(layout, "github_app_configured", lambda: configured)
    monkeypatch.setattr(layout, "resolve_org_ids", lambda orgs: {})
    monkeypatch.setattr("base.portal.read_managers", lambda: ["manager@example.test"])


@pytest.mark.parametrize("configured", [True, False])
def test_landing_page_matches_legacy(client, monkeypatch, configured):
    status, expected = legacy_get("/", monkeypatch, configured)
    stub_new(monkeypatch, configured)
    response = client.get("/")
    assert response.status_code == status
    assert htmlcmp.same(expected, response.get_data(as_text=True)), htmlcmp.first_difference(
        expected, response.get_data(as_text=True))
    assert ("GitHub App setup" in expected) == configured


@pytest.mark.parametrize("rd", ["", "?rd=%2Fmanage%2Factivity", "?rd=https%3A%2F%2Fx.example%2Fa%3Fb%3D1%26c%3D2",
                                "?other=1&rd=%22quote%22"])
def test_login_redirect_matches_legacy(client, monkeypatch, rd):
    path = "/login-redirect" + rd
    status, expected = legacy_get(path, monkeypatch, True)
    response = client.get(path)
    assert response.status_code == status == 200
    assert htmlcmp.same(expected, response.get_data(as_text=True)), htmlcmp.first_difference(
        expected, response.get_data(as_text=True))


def test_login_redirect_cannot_close_script(client):
    body = client.get("/login-redirect?rd=</script><b>x").get_data(as_text=True)
    assert "</script><b>" not in body.split("setTimeout")[1]


def test_login_redirect_is_public(client):
    assert client.get("/login-redirect").status_code == 200


def test_settings_used(client):
    assert settings.PUBLIC_BASE_URL in client.get("/login-redirect?rd=x").get_data(as_text=True)
    assert re.search(r"<title>", client.get("/").get_data(as_text=True))

