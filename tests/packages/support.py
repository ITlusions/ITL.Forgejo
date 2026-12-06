"""Shared helpers: drive the legacy Handler and the Flask app with the same fake scan data."""

import time
from datetime import UTC, datetime

import legacy
import pytest

from base.app import create_app

EMAIL = "manager@example.test"
HEADERS = {"X-Auth-Request-Email": EMAIL}
NOW = datetime(2026, 12, 6, 12, 0, 0, tzinfo=UTC)


class FrozenDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW if tz else NOW.replace(tzinfo=None)


def scan_data(rows, published_error="", source_error="", repos_scanned=3, finished="2026-12-06T11:30:00Z"):
    return {"rows": rows, "published_error": published_error, "source_error": source_error,
            "repos_scanned": repos_scanned, "finished": finished}


def row(ptype, name, status, **kw):
    base = {"type": ptype, "name": name, "repo": "ITlusions/" + name, "owner": "ITlusions", "path": "", "source_version": "",
            "detail": "", "published_version": "", "versions": 0, "updated": "", "published": False, "source": False,
            "status": status}
    base.update(kw)
    return base


def typical_rows():
    return [
        row("container", "webhook-receiver", "in-sync", path="images/webhook-receiver/Dockerfile", detail="base python:3.13-slim",
            published=True, source=True, published_version="1.4.0", versions=7, updated="2026-12-01T10:00:00Z"),
        row("helm", "itl-forgejo", "source-ahead", path="charts/itl-forgejo/Chart.yaml", published=True, source=True,
            published_version="0.9.0", source_version="0.10.0", versions=12, updated="2026-11-20T08:00:00Z"),
        row("pypi", "itl-cli", "registry-only", published=True, published_version="2.0.1", versions=3, updated="2026-10-01T08:00:00Z"),
        row("pypi", "new-lib", "source-only", path="lib/pyproject.toml", source=True, source_version="0.1.0"),
        row("helm", "orphan", "source-only", repo="", path="Chart.yaml", source=True, source_version="1.0.0"),
    ]


def make_legacy_handler(m, path, headers=None):
    """A legacy Handler without a socket: collects what it would have sent."""
    class Fake(m.Handler):
        def __init__(self):
            self.path = path
            self.headers = HEADERS if headers is None else headers
            self.out = None
            self.redirect = None

        def _respond(self, status, message, content_type="text/plain"):
            self.out = (status, message)

        def send_response(self, code):
            self.redirect = [code]

        def send_header(self, key, value):
            self.redirect.append((key, value))

        def end_headers(self):
            pass
    return Fake()

@pytest.fixture()
def lm(monkeypatch):
    """The legacy module with network, scan thread and clock stubbed."""
    m = legacy.load()
    monkeypatch.setattr(m, "read_managers", lambda: [EMAIL])
    monkeypatch.setattr(m, "ensure_package_scan", lambda force=False: None)
    monkeypatch.setattr(m, "datetime", FrozenDatetime)
    monkeypatch.setattr(m, "append_audit", lambda *a: None)
    return m


@pytest.fixture()
def client(monkeypatch):
    import base.layout
    import base.portal
    import base.services.packages as svc
    import base.views.packages as views
    monkeypatch.setattr(base.portal, "read_managers", lambda: [EMAIL])
    monkeypatch.setattr(svc, "ensure_package_scan", lambda force=False: None)
    monkeypatch.setattr(base.layout, "datetime", FrozenDatetime)
    monkeypatch.setattr(views, "append_audit", lambda *a: None)
    return create_app(validate=False).test_client()


def set_scan(monkeypatch, lm, data, running=False, done=0, total=0):
    """Same cached scan state on both sides."""
    import base.services.packages as svc
    state = {"at": time.time(), "running": running, "data": data, "started": 0.0, "done": done, "total": total}
    monkeypatch.setattr(lm, "_package_scan", dict(state))
    monkeypatch.setattr(svc, "_package_scan", dict(state))


def legacy_get(lm, path):
    handler = make_legacy_handler(lm, path)
    handler.do_GET()
    return handler.out


def normalize_quotes(text: str) -> str:
    """html.escape writes &#x27; and &quot; where Jinja writes &#39; and &#34;; same characters."""
    return text.replace("&#x27;", "&#39;").replace("&quot;", "&#34;")

