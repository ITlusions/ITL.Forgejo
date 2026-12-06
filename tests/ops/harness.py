"""Side-by-side harness: the legacy handler and the Flask app get the same stubbed data and the
same frozen clock, then their output is compared."""

import io
from datetime import UTC, datetime

import htmlcmp
import legacy
import pytest

IDENTITY = "manager@example.test"
HEADERS = {"X-Auth-Request-Email": IDENTITY}
NOW = datetime(2026, 12, 6, 12, 0, 0, tzinfo=UTC)

OP_NAMES = (
    "list_recent_reconciler_runs", "get_reconciler_run", "delete_reconciler_runs", "read_audit", "append_audit",
    "read_managers", "write_managers", "list_webhook_deliveries", "redeliver_webhook", "read_credential",
    "list_org_owners", "list_org_directory", "list_ciintegrations", "github_app_configured", "app_installed_on",
    "resolve_org_ids",
)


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
            "delete_result": None,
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


def _fake_handler_class():
    legacy_module = legacy.load()

    class Fake(legacy_module.Handler):
        def __init__(self, path, headers, body=b""):
            self.path = path
            self.headers = {**headers, "Content-Length": str(len(body))}
            self.rfile = io.BytesIO(body)
            self.wfile = io.BytesIO()
            self.out = None
            self.sent_headers = {}

        def _respond(self, status, message, content_type="text/plain"):
            self.out = (status, message, content_type)

        def send_response(self, code, message=None):
            self.status = code

        def send_header(self, key, value):
            self.sent_headers[key] = value

        def end_headers(self):
            pass

    return Fake


def legacy_request(world, method, path, body=b"", headers=None):
    """Returns (status, text, content_type, extra headers)."""
    legacy_module = legacy.load()
    for name in OP_NAMES:
        setattr(legacy_module, name, world.funcs[name])
    handler = _fake_handler_class()(path, HEADERS if headers is None else headers, body)
    getattr(handler, "do_" + method)()
    if handler.out is None:
        return handler.status, handler.wfile.getvalue().decode(), handler.sent_headers["Content-Type"], handler.sent_headers
    status, text, content_type = handler.out
    return status, text, content_type, {}


@pytest.fixture
def worlds(monkeypatch):
    """Factory: ``legacy_world, new_world = worlds(**data)``; both frozen to the same instant."""
    import base.layout
    import base.portal
    import base.services.audit
    import base.services.ciintegrations
    import base.services.credentials
    import base.services.github
    import base.services.managers
    import base.services.runs

    legacy_module = legacy.load()
    monkeypatch.setattr(legacy_module, "datetime", FrozenDatetime)
    monkeypatch.setattr(base.layout, "datetime", FrozenDatetime)

    def make(**data):
        old, new = World(**data), World(**data)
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
        }
        for name, modules in targets.items():
            for module in modules:
                monkeypatch.setattr(module, name, new.funcs[name])
        return old, new

    return make


@pytest.fixture
def client():
    from base.app import create_app

    return create_app(validate=False).test_client()


def assert_same_html(legacy_text, new_text):
    # Jinja escapes quotes as &#34; and &#39;, html.escape as &quot; and &#x27;: same characters.
    new_text = new_text.replace("&#34;", "&quot;").replace("&#39;", "&#x27;")
    assert htmlcmp.same(legacy_text, new_text), htmlcmp.first_difference(legacy_text, new_text)
