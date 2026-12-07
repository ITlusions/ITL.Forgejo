"""The Overview resource page: tabs, Essentials, and the permissions GitHub really granted."""

import pytest
from manage.support import make_cr
from snapshots import Snapshots

from base.services import github
from base.views import overview

snap = Snapshots("startdash")

APP_RECORD = {"id": 912345, "slug": "itl-ci-onboarding", "owner": {"login": "ITlusions-Owner"},
              "events": ["repository"], "permissions": {"metadata": "read", "issues": "write"}}
SECRETS = ("SECRET-PEM-BODY", "SECRET-CLIENT", "SECRET-WEBHOOK")


def page(client, query=""):
    response = client.get("/manage/overview" + query, headers={"X-Auth-Request-Email": "manager@example.test"})
    assert response.status_code == 200
    return response.get_data(as_text=True)


def stub_github(monkeypatch, record=APP_RECORD, deliveries=None, fail_deliveries=False, calls=None):
    def request(method, path, jwt=None):
        if calls is not None:
            calls.append(path)
        if path == "/app":
            return record
        if fail_deliveries:
            raise RuntimeError("deliveries unreadable")
        return deliveries or []
    monkeypatch.setattr(github, "_github_app_request", request)


def with_secrets(world):
    world.credentials = {"slug": "itl-ci-onboarding", "app_id": "912345", "pem": SECRETS[0],
                         "client_secret": SECRETS[1], "webhook_secret": SECRETS[2]}


def test_header_buttons_and_essentials(world, client):
    world.crs = [make_cr("a-ci", repo_name="A"), make_cr("b-ci", repo_name="B", phase="Failed")]
    body = page(client)
    assert "<h1>itl-ci-onboarding</h1>" in body and "GitHub App · ITlusions" in body
    for label in ("Refresh", "Install on orgs", "Open App on GitHub", "Remove configuration"):
        assert label in body
    assert 'class="essentials card"' in body
    for row in ("App", "Status", "Webhook", "Orgs", "Last reconcile", "Default auth"):
        assert f"<dt>{row}</dt>" in body
    assert "itl-ci-onboarding (id 6078637)" in body


def test_unreadable_github_gives_null_permissions_and_unknown_webhook(world, client):
    body = page(client)
    dialog = body.split('id="ov-json"')[1].split("</dialog>")[0]
    assert "&#34;permissions&#34;: null" in dialog and "&#34;events&#34;: null" in dialog
    assert "Unknown" in body and "delivery log could not be read" in body


def test_tabs_are_real_links_and_unknown_tab_falls_back(world, client):
    body = page(client)
    for href in ("/manage/overview?tab=properties", "/manage/overview?tab=attention", "/manage/overview?tab=started"):
        assert f'href="{href}"' in body
    assert 'class="tab active" href="/manage/overview"' in body
    assert page(client, "?tab=nonsense") == body


def test_monitoring_tab_has_tiles_chart_and_attention_preview(world, client):
    world.crs = [make_cr(f"c{i}-ci", repo_name=f"R{i}", phase="Failed", message="boom") for i in range(5)]
    world.runs = [{"name": "run-1", "startTime": "2026-12-06T03:55:00Z", "completionTime": "2026-12-06T03:55:10Z", "outcome": "succeeded"}]
    body = page(client)
    assert "Reconciler runs" in body and "run-1" in body
    assert "Needs attention (5)" in body
    assert 'href="/manage/overview?tab=attention">All 5</a>' in body
    assert body.count('class="a-title"') == 3  # the preview shows three, the tab shows all


def test_attention_tab_lists_every_item(world, client):
    world.crs = [make_cr(f"c{i}-ci", repo_name=f"R{i}", phase="Failed", message="boom") for i in range(5)]
    body = page(client, "?tab=attention")
    assert body.count('class="a-title"') == 5
    assert "Reconciler runs" not in body


def test_properties_show_the_granted_permissions_and_events(world, client, monkeypatch):
    stub_github(monkeypatch)
    body = page(client, "?tab=properties")
    assert "issues: write, metadata: read" in body  # sorted, exactly what GitHub reports
    assert "members" not in body.split("<dt>Permissions</dt>")[1].split("</dd>")[0]
    assert "<dt>Owner</dt><dd>ITlusions-Owner</dd>" in body
    assert "<dt>Events</dt><dd>repository</dd>" in body
    assert "/github-webhook" in body


def test_properties_never_substitute_requested_for_granted(world, client):
    body = page(client, "?tab=properties")  # GitHub unreadable in the fixture
    assert "could not be read from GitHub" in body
    permissions = body.split("<dt>Permissions</dt>")[1].split("</dd>")[0]
    assert "metadata" not in permissions and "contents" not in permissions


def test_json_view_is_the_non_secret_app_record(world, client, monkeypatch):
    with_secrets(world)
    stub_github(monkeypatch)
    body = page(client)
    assert "JSON view" in body and 'id="ov-json"' in body
    dialog = body.split('id="ov-json"')[1].split("</dialog>")[0]
    assert "&#34;slug&#34;: &#34;itl-ci-onboarding&#34;" in dialog
    assert "&#34;metadata&#34;: &#34;read&#34;" in dialog


@pytest.mark.parametrize("tab", ["", "?tab=properties", "?tab=attention", "?tab=started"])
def test_no_credential_value_is_ever_rendered(world, client, monkeypatch, tab):
    with_secrets(world)
    stub_github(monkeypatch)
    body = page(client, tab)
    for secret in SECRETS:
        assert secret not in body


def test_github_reads_are_cached_and_survive_failure(world, client, monkeypatch):
    calls = []
    stub_github(monkeypatch, calls=calls)
    page(client)
    page(client, "?tab=properties")
    assert calls.count("/app") == 1
    overview.reset_app_facts()
    page(client)
    assert calls.count("/app") == 2


def test_app_remove_dialog_keeps_the_typed_confirmation(world, client):
    body = page(client)
    dialog = body.split('id="removeApp"')[1].split("</dialog>")[0]
    assert 'action="/manage/app/remove"' in dialog
    assert 'data-confirm="itl-ci-onboarding"' in dialog and 'id="removeAppBtn"' in dialog


def test_not_configured_offers_setup_instead_of_actions(world, client):
    world.app_configured = False
    world.credentials = {}
    body = page(client)
    assert "Run setup" in body and "Remove configuration" not in body and "Install on orgs" not in body
    assert "Not configured" in body


@pytest.mark.parametrize("delivery,expected", [
    (False, ("Unknown", "neutral")),
    (None, ("No deliveries yet", "neutral")),
    ({"status_code": 200, "delivered_at": "2026-12-06T03:00:00Z"}, ("Receiving", "green")),
    ({"status_code": 500, "delivered_at": "2026-12-06T03:00:00Z"}, ("Last delivery failed", "red")),
    ({"status_code": 0, "delivered_at": "2026-12-06T03:00:00Z"}, ("Last delivery failed", "red")),
])
def test_webhook_state(delivery, expected):
    facts = {"ok": True, "delivery": delivery}
    assert overview._webhook_state(True, facts)[:2] == expected


def test_webhook_state_without_app_or_record():
    assert overview._webhook_state(False, {})[:2] == ("Not configured", "amber")
    assert overview._webhook_state(True, {"ok": False, "delivery": None})[:2] == ("Unknown", "neutral")


def test_webhook_line_reports_the_real_last_delivery(world, client, monkeypatch):
    stub_github(monkeypatch, deliveries=[{"status_code": 200, "delivered_at": "2026-12-06T03:00:00Z"}])
    assert "Receiving" in page(client)
    overview.reset_app_facts()
    stub_github(monkeypatch, deliveries=[{"status_code": 401, "delivered_at": "2026-12-06T03:00:00Z"}])
    assert "Last delivery failed" in page(client)


def test_get_started_reflects_real_state(world, client):
    world.crs = []
    world.installed = {"ITlusions": False}
    body = page(client, "?tab=started")
    assert "Credentials are stored." in body and "Not installed on: ITlusions" in body
    world.app_configured = False
    world.crs = [make_cr("a-ci", repo_name="A")]
    body = page(client, "?tab=started")
    assert "No credentials stored yet." in body and "Available once the App is configured." in body
    assert "1 integration exists." in body


def test_overview_page_digests(world, client, monkeypatch):
    world.crs = [make_cr("a-ci", repo_name="A"), make_cr("b-ci", repo_name="B", phase="Failed", message="boom")]
    world.installed = {"ITlusions": True}
    stub_github(monkeypatch, deliveries=[{"status_code": 200, "delivered_at": "2026-12-06T03:00:00Z"}])
    for tab in ("", "?tab=properties", "?tab=attention", "?tab=started"):
        overview.reset_app_facts()
        snap.check(page(client, tab), html=True)
