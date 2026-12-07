"""Fixtures for the integrations area: the manage test world plus fakes for everything this area reads from other
places (audit trail, GitHub repo lists, reconciler logs, access failures, identity bindings), so no test reaches a
cluster or the network."""

import pytest
from manage.support import World

from base.app import create_app
from base.services import access_failures, audit, identity, nav_counts, org_repos, runs


class IntegrationsWorld(World):
    def __init__(self):
        super().__init__()
        self.audit_entries = []
        self.org_repo_lists = {}  # org -> list of {"name", "archived"} or None for "could not read"
        self.run_logs = {}  # run name -> log text
        self.failures = []
        self.last = {}  # (integration, operation) -> dict
        self.bindings = []


@pytest.fixture
def world(monkeypatch):
    fake = IntegrationsWorld()
    fake.install(monkeypatch)
    nav_counts.reset()
    monkeypatch.setattr(audit, "read_audit", lambda: list(fake.audit_entries))
    monkeypatch.setattr(org_repos, "list_org_repos", lambda org: fake.org_repo_lists.get(org))
    monkeypatch.setattr(runs, "get_reconciler_run", lambda name: {"logs": fake.run_logs[name]} if name in fake.run_logs else None)
    monkeypatch.setattr(access_failures, "SOURCE_AVAILABLE", True, raising=False)
    monkeypatch.setattr(access_failures, "list_failures", lambda hours=24, integration=None: [
        f for f in fake.failures if integration is None or f["integration"] == integration], raising=False)
    monkeypatch.setattr(access_failures, "last_result", lambda integration, operation: fake.last.get((integration, operation)), raising=False)
    monkeypatch.setattr(identity, "bindings_for_integration", lambda name: list(fake.bindings), raising=False)
    yield fake
    nav_counts.reset()


@pytest.fixture
def client(world):
    return create_app(validate=False).test_client()
