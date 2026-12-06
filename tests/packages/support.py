"""Shared helpers: drive the Flask app with fake scan data and compare against the stored references."""

import hashlib
import json
import time
from datetime import UTC, datetime

import pytest
from snapshots import Snapshots

from base.app import create_app

EMAIL = "manager@example.test"
HEADERS = {"X-Auth-Request-Email": EMAIL}
NOW = datetime(2026, 12, 6, 12, 0, 0, tzinfo=UTC)

# One instance for the whole area: every instance saves its own copy of the file.
snap = Snapshots("packages")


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


def set_scan(monkeypatch, data, running=False, done=0, total=0):
    """Seed the cached scan state."""
    import base.services.packages as svc
    state = {"at": time.time(), "running": running, "data": data, "started": 0.0, "done": done, "total": total}
    monkeypatch.setattr(svc, "_package_scan", dict(state))


def jsonable(value):
    """Tuples become lists, as they do in the stored file."""
    return json.loads(json.dumps(value))


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:20] + f" len:{len(text)}"


def normalize_quotes(text: str) -> str:
    """Jinja writes &#39; and &#34; where the stored pages have &#x27; and &quot;; same characters."""
    return text.replace("&#x27;", "&#39;").replace("&quot;", "&#34;")
