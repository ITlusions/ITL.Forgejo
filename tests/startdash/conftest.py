"""Fixtures for the start / setup / dashboard / overview pages: the manage fake world plus quiet shell services."""

import pytest
from manage.support import World

from base import layout, portal
from base.app import create_app
from base.services import credentials, github, nav_counts
from base.views import overview

EMAIL = "manager@example.test"
HEADERS = {"X-Auth-Request-Email": EMAIL}


def _github_down(method, path, jwt=None):
    raise RuntimeError("no GitHub in tests")


@pytest.fixture(autouse=True)
def quiet_services():
    """No cached badge counts or GitHub reads leak between tests."""
    nav_counts.reset()
    overview.reset_app_facts()
    yield
    nav_counts.reset()
    overview.reset_app_facts()


@pytest.fixture
def world(monkeypatch):
    fake = World()
    fake.install(monkeypatch)
    # No real GitHub call from a page test: the App record reads as unavailable unless a test says otherwise
    # (see stub_github in test_overview.py, which swaps in canned answers for the same two functions).
    monkeypatch.setattr(github, "app_jwt", lambda: "jwt")
    monkeypatch.setattr(github, "_github_app_request", _github_down)
    return fake


def _app_with_default_counts():
    """create_app imports the other areas, whose modules register their own nav-count providers at import time.
    Reset afterwards so these tests always see the default (no badge) providers, whatever was imported before."""
    app = create_app(validate=False)
    nav_counts.reset()
    return app


@pytest.fixture
def client(world):
    return _app_with_default_counts().test_client()


@pytest.fixture
def plain_client(monkeypatch):
    """A client without the manage world, for the public and setup pages."""
    monkeypatch.setattr(portal, "read_managers", lambda: [EMAIL])
    monkeypatch.setattr(credentials, "github_app_configured", lambda: False)
    monkeypatch.setattr(credentials, "read_credential", lambda key: None)
    monkeypatch.setattr(layout, "github_app_configured", lambda: False)
    monkeypatch.setattr(layout, "resolve_org_ids", lambda orgs: {})
    client = _app_with_default_counts().test_client()
    nav_counts.register_provider("integrations", lambda: None)
    return client
