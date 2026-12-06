"""The running build's version: image build args become APP_VERSION and APP_REVISION."""

import json

import pytest

from base import version as build_version
from base.app import create_app
from base.layout import _sidebar_html


@pytest.fixture
def client():
    return create_app(validate=False).test_client()


def test_label_is_empty_for_a_local_run(monkeypatch):
    monkeypatch.delenv("APP_VERSION", raising=False)
    assert build_version.label() == ""


@pytest.mark.parametrize("version, revision, expected", [
    ("0.1.1", "a4f24a6d1c3e9b", "v0.1.1 (a4f24a6)"),
    ("v0.1.1", "a4f24a6", "v0.1.1 (a4f24a6)"),
    ("0.1.0-develop.3-d8e5564", "unknown", "v0.1.0-develop.3-d8e5564"),
    ("0.1.1", "", "v0.1.1"),
])
def test_label(monkeypatch, version, revision, expected):
    monkeypatch.setenv("APP_VERSION", version)
    monkeypatch.setenv("APP_REVISION", revision)
    assert build_version.label() == expected


def test_info_defaults_mark_a_local_build(monkeypatch):
    monkeypatch.delenv("APP_VERSION", raising=False)
    monkeypatch.delenv("APP_REVISION", raising=False)
    assert build_version.info() == {"version": "dev", "revision": "unknown"}


def test_version_endpoint_reports_the_build(client, monkeypatch):
    monkeypatch.setenv("APP_VERSION", "0.1.1")
    monkeypatch.setenv("APP_REVISION", "a4f24a6d1c3e9b")
    response = client.get("/version")
    assert response.status_code == 200
    assert response.mimetype == "application/json"
    assert json.loads(response.data) == {"version": "0.1.1", "revision": "a4f24a6d1c3e9b"}


def test_sidebar_shows_the_version_only_when_set(monkeypatch):
    monkeypatch.delenv("APP_VERSION", raising=False)
    assert "v0.1.1" not in _sidebar_html("dashboard")
    monkeypatch.setenv("APP_VERSION", "0.1.1")
    monkeypatch.setenv("APP_REVISION", "a4f24a6")
    assert "v0.1.1 (a4f24a6)" in _sidebar_html("dashboard")


def test_sidebar_escapes_the_version(monkeypatch):
    monkeypatch.setenv("APP_VERSION", "<b>x</b>")
    assert "<b>x</b>" not in _sidebar_html("dashboard")
