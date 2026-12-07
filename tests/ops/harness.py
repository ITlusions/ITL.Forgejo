"""Harness: the Flask app gets stubbed data and a frozen clock, and its output is compared with the stored
references in tests/snapshots/ops.json."""

from datetime import UTC, datetime

import pytest
from snapshots import Snapshots

snap = Snapshots("ops")
IDENTITY = "manager@example.test"
HEADERS = {"X-Auth-Request-Email": IDENTITY}
NOW = datetime(2026, 12, 6, 12, 0, 0, tzinfo=UTC)


class FrozenDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW if tz else NOW.replace(tzinfo=None)


class World:
    """Stubbed data functions that record every write, so both sides can be compared."""

    def __init__(self, **data):
        self.calls = []
        self.data = {
            "runs": [], "run_details": {}, "audit": [], "managers": [IDENTITY], "deliveries": [], "credentials": {},
            "owners": [], "directory": [], "cis": [], "app_configured": True, "redeliver_error": None,
            "delete_result": None, "schedule": None,
        }
        self.data.update(data)
        d = self.data
        self.funcs = {
            "list_recent_reconciler_runs": lambda limit=10: [dict(r) for r in d["runs"]][:limit],
            "get_reconciler_run": lambda name: d["run_details"].get(name),
            "delete_reconciler_runs": self._delete_runs,
            "read_audit": lambda: list(d["audit"]),
            "append_audit": lambda who, action, target: self.calls.append(("audit", who, action, target)),
            "read_managers": lambda: None if d["managers"] is None else list(d["managers"]),
            "write_managers": lambda ms: self.calls.append(("write_managers", list(ms))),
            "list_webhook_deliveries": lambda limit=30: d["deliveries"],
            "redeliver_webhook": self._redeliver,
            "read_credential": lambda key: d["credentials"].get(key),
            "list_org_owners": lambda org: list(d["owners"]),
            "list_org_directory": lambda: d["directory"],
            "list_ciintegrations": lambda: [dict(c) for c in d["cis"]],
            "github_app_configured": lambda: d["app_configured"],
            "app_installed_on": lambda org: True,
            "resolve_org_ids": lambda orgs: {},
            "read_reconcile_schedule": lambda: d["schedule"],
        }

    def _delete_runs(self, names):
        self.calls.append(("delete_runs", list(names)))
        if self.data["delete_result"] is not None:
            return self.data["delete_result"]
        return list(names), []

    def _redeliver(self, delivery_id):
        self.calls.append(("redeliver", delivery_id))
        if self.data["redeliver_error"]:
            raise RuntimeError(self.data["redeliver_error"])


@pytest.fixture
def world(monkeypatch):
    """Factory: ``world(**data)`` patches the data functions of the app and freezes its clock."""
    import base.layout
    import base.portal
    import base.services.audit
    import base.services.ciintegrations
    import base.services.credentials
    import base.services.github
    import base.services.managers
    import base.services.reconcile_schedule
    import base.services.runs
    import base.views.managers

    monkeypatch.setattr(base.layout, "datetime", FrozenDatetime)
    # The "GitHub owner" lookup is cached for a minute; every test starts with an empty cache.
    base.views.managers.forget_org_owners()

    def make(**data):
        new = World(**data)
        targets = {
            "list_recent_reconciler_runs": [base.services.runs], "get_reconciler_run": [base.services.runs],
            "delete_reconciler_runs": [base.services.runs], "read_audit": [base.services.audit],
            "append_audit": [base.services.audit],
            "read_managers": [base.services.managers, base.portal],
            "write_managers": [base.services.managers, base.portal],
            "list_webhook_deliveries": [base.services.github], "redeliver_webhook": [base.services.github],
            "read_credential": [base.services.credentials],
            "list_org_owners": [base.services.github, base.portal],
            "list_org_directory": [base.services.github],
            "list_ciintegrations": [base.services.ciintegrations],
            "github_app_configured": [base.layout], "app_installed_on": [base.layout],
            "resolve_org_ids": [base.layout],
            "read_reconcile_schedule": [base.services.reconcile_schedule],
        }
        for name, modules in targets.items():
            for module in modules:
                monkeypatch.setattr(module, name, new.funcs[name])
        return new

    return make


@pytest.fixture
def client():
    from base.app import create_app

    return create_app(validate=False).test_client()


def check_html(text):
    # Jinja escapes quotes as &#34; and &#39;, html.escape as &quot; and &#x27;: same characters.
    snap.check(text.replace("&#34;", "&quot;").replace("&#39;", "&#x27;"), html=True)