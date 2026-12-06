import re

import pytest
from snapshots import Snapshots

from base import layout
from base.app import create_app
from base.config import settings
from base.services import credentials

snap = Snapshots("public")


@pytest.fixture
def client():
    return create_app(validate=False).test_client()


def test_healthz(client):
    response = client.get("/healthz")
    assert (response.status_code, response.get_data(as_text=True)) == (200, "ok")


@pytest.mark.parametrize("path", ["/nope", "/manage/nope", "/setup/import-x"])
def test_unknown_get_is_plain_404(client, path):
    response = client.get(path)
    assert (response.status_code, response.get_data(as_text=True)) == (404, "not found")
    assert response.mimetype == "text/plain"


@pytest.mark.parametrize("method,path", [("post", "/healthz"), ("post", "/"), ("get", "/setup/import"),
                                         ("post", "/nope"), ("get", "/manage/app/remove")])
def test_wrong_method_is_plain_404(client, method, path):
    response = getattr(client, method)(path)
    assert (response.status_code, response.get_data(as_text=True)) == (404, "not found")


def test_favicon_ico_serves_the_png(client):
    # There is no .ico asset; browsers asking for /favicon.ico get the same PNG.
    ico, png = client.get("/favicon.ico"), client.get("/favicon.png")
    assert (ico.status_code, ico.mimetype) == (200, "image/png")
    assert ico.get_data() == png.get_data()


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


def test_pwa_manifest_matches_reference(client):
    response = client.get("/manifest.webmanifest")
    assert response.status_code == 200
    assert response.mimetype == "application/manifest+json"
    assert response.headers["Cache-Control"] == "public, max-age=3600"
    snap.check(response.get_data(as_text=True))


def test_missing_image_is_404(client, monkeypatch, tmp_path):
    from base.views import public
    monkeypatch.setattr(public, "IMAGE_DIR", tmp_path)
    assert client.get("/favicon.png").status_code == 404
    assert client.get("/pwa-icon-192.png").get_data(as_text=True) == "not found"


def stub_new(monkeypatch, configured):
    monkeypatch.setattr(credentials, "github_app_configured", lambda: configured)
    monkeypatch.setattr(credentials, "read_credential", lambda key: {"app_id": "6078637"}.get(key))
    monkeypatch.setattr(layout, "github_app_configured", lambda: configured)
    monkeypatch.setattr(layout, "resolve_org_ids", lambda orgs: {})
    monkeypatch.setattr("base.portal.read_managers", lambda: ["manager@example.test"])


@pytest.mark.parametrize("configured", [True, False])
def test_landing_page_matches_reference(client, monkeypatch, configured):
    stub_new(monkeypatch, configured)
    response = client.get("/")
    body = response.get_data(as_text=True)
    snap.check(response.status_code)
    snap.check(body, html=True)
    assert ("GitHub App setup" in body) == configured


@pytest.mark.parametrize("rd", ["", "?rd=%2Fmanage%2Factivity", "?rd=https%3A%2F%2Fx.example%2Fa%3Fb%3D1%26c%3D2",
                                "?other=1&rd=%22quote%22"])
def test_login_redirect_matches_reference(client, monkeypatch, rd):
    path = "/login-redirect" + rd
    stub_new(monkeypatch, True)
    response = client.get(path)
    snap.check(response.status_code)
    snap.check(response.get_data(as_text=True), html=True)


def test_login_redirect_cannot_close_script(client):
    body = client.get("/login-redirect?rd=</script><b>x").get_data(as_text=True)
    assert "</script><b>" not in body.split("setTimeout")[1]


def test_login_redirect_is_public(client):
    assert client.get("/login-redirect").status_code == 200


def test_settings_used(client):
    assert settings.PUBLIC_BASE_URL in client.get("/login-redirect?rd=x").get_data(as_text=True)
    assert re.search(r"<title>", client.get("/").get_data(as_text=True))

