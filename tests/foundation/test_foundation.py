"""Shared shell pieces: nav links and badges, filter box, drawer hooks, nav_counts, feeds, macros, CSV helper."""

import csv
import io

import pytest
from flask import render_template_string

from base import layout
from base.services import nav_counts

EMAIL = "manager@example.test"
HEADERS = {"X-Auth-Request-Email": EMAIL}


@pytest.fixture(autouse=True)
def _fresh_counts():
    nav_counts.reset()
    yield
    nav_counts.reset()


@pytest.fixture
def client(monkeypatch):
    import base.portal
    import base.services.ciintegrations as cis
    from base.app import create_app

    monkeypatch.setattr(base.portal, "read_managers", lambda: [EMAIL])
    monkeypatch.setattr(cis, "list_ciintegrations", list)
    monkeypatch.setattr(layout, "github_app_configured", lambda: True)
    monkeypatch.setattr(layout, "app_installed_on", lambda org: True)
    return create_app(validate=False).test_client()


# nav and badges

def test_nav_order_and_labels():
    labels = [label for _k, _h, label, _i in layout._NAV]
    assert labels == [
        "Dashboard", "Overview", "Activity log", "Access control (IAM)", "Diagnose and solve problems",
        "Integrations", "Runners", "Identity", "Pipelines", "Packages", "Configuration", "GitHub App", "Forgejo",
        "Webhook deliveries", "Access failures", "Audit log", "Re-provision",
    ]
    hrefs = {k: h for k, h, _l, _i in layout._NAV}
    assert hrefs["activity"] == "/manage/activity" and hrefs["managers"] == "/manage/managers"
    for href in ("/manage/diagnose", "/manage/runners", "/manage/identity", "/manage/github-app", "/manage/forgejo",
                 "/manage/access-failures"):
        assert href in hrefs.values()


def test_badge_hidden_when_none_and_shown_with_a_count():
    html_none = layout._sidebar_html("dashboard", counts={"integrations": None, "runners": None})
    assert "side-badge" not in html_none
    shown = layout._sidebar_html("dashboard", counts={"integrations": 7, "runners": None, "access_failures": 3})
    assert shown.count("side-badge") == 2
    assert '<span class="side-badge" aria-label="7 items">7</span>' in shown
    assert 'side-badge warn" aria-label="3 items">3<' in shown


def test_zero_access_failures_is_not_warn_toned():
    shown = layout._sidebar_html("dashboard", counts={"access_failures": 0})
    assert 'class="side-badge"' in shown and "side-badge warn" not in shown


def test_sidebar_has_filter_box_and_drawer_hooks():
    html = layout._sidebar_html("dashboard", counts={})
    assert 'id="sideFilter"' in html and 'placeholder="Filter menu"' in html
    assert 'id="mainNav"' in html and 'id="sideEmpty"' in html
    top = layout._topbar_html("a@b.test")
    assert 'id="menuBtn"' in top and 'id="topSearchBtn"' in top


def test_new_pages_render_with_the_new_nav(client):
    # Every new area is a real page now; the foundation skeleton text must be gone from all of them.
    for url in ("/manage/diagnose", "/manage/runners", "/manage/identity", "/manage/github-app", "/manage/forgejo",
                "/manage/access-failures"):
        response = client.get(url, headers=HEADERS)
        assert response.status_code == 200, url
        text = response.get_data(as_text=True)
        assert "This page is being built" not in text, url
        assert 'id="mainNav"' in text, url
        assert f'href="{url}"' in text and "Filter menu" in text
        assert 'class="side-link active"' in text


def test_skeleton_pages_need_identity(client):
    assert client.get("/manage/runners").status_code == 403


# nav_counts

def test_default_providers_give_no_badge_and_integrations_counts(monkeypatch):
    import base.services.ciintegrations as cis

    monkeypatch.setattr(cis, "list_ciintegrations", lambda: [{"name": "a"}, {"name": "b"}])
    assert nav_counts.get_counts() == {"integrations": 2, "runners": None, "identity": None, "access_failures": None}


def test_provider_registration_cache_and_failures(monkeypatch):
    calls = []

    def provider():
        calls.append(1)
        return 4

    nav_counts.register_provider("runners", provider)
    assert nav_counts.count_for("runners") == 4 and nav_counts.count_for("runners") == 4
    assert len(calls) == 1  # cached inside the TTL
    monkeypatch.setattr(nav_counts, "TTL_SECONDS", 0.0)
    nav_counts.count_for("runners")
    assert len(calls) == 2

    nav_counts.register_provider("identity", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    assert nav_counts.count_for("identity") is None
    nav_counts.register_provider("identity", lambda: True)  # bool is not a count
    assert nav_counts.count_for("identity") is None
    nav_counts.register_provider("identity", lambda: -1)
    assert nav_counts.count_for("identity") is None
    with pytest.raises(KeyError):
        nav_counts.register_provider("nope", lambda: 1)


def test_sidebar_uses_cached_real_counts(monkeypatch):
    nav_counts.register_provider("runners", lambda: 5)
    monkeypatch.setattr(nav_counts, "_integrations_count", lambda: None)
    assert '<span class="side-badge" aria-label="5 items">5</span>' in layout._sidebar_html("runners")


# feeds

def _ci(name, phase, **extra):
    return {"namespace": "forgejo", "name": name, "phase": phase, "message": "boom", "age": "", "lastReconcileTime": "", **extra}


def test_attention_items_carry_source_timestamps_only(monkeypatch):
    from datetime import UTC, datetime, timedelta

    monkeypatch.setattr(layout, "github_app_configured", lambda: True)
    monkeypatch.setattr(layout, "app_installed_on", lambda org: True)
    when = (datetime.now(UTC) - timedelta(hours=3)).isoformat()
    items = {i["title"]: i for i in layout._attention_items([
        _ci("failed", "Failed", lastReconcileTime=when),
        _ci("pending", "", age=when),
        _ci("deleting", "Ready", deleteRequested=True),
        _ci("failed-no-time", "Failed"),
    ])}
    assert items["failed"]["ago"] == "3 hours ago" and items["failed"]["at"] == when
    assert items["pending"]["ago"] == "3 hours ago"
    assert "at" not in items["deleting"] and "ago" not in items["deleting"]
    assert "at" not in items["failed-no-time"]


def test_search_items_have_page_chips_and_new_pages(client):
    data = client.get("/manage/search.json", headers=HEADERS).get_json()
    pages = [i for i in data if i["group"] == "Pages"]
    assert all(i["chip"] == "Page" for i in pages)
    assert {"/manage/runners", "/manage/identity", "/manage/access-failures", "/manage/diagnose"} <= {i["href"] for i in pages}
    assert not any("chip" in i for i in data if i["group"] != "Pages")


def test_shell_js_renders_chip_and_relative_time(client):
    text = client.get("/manage/runners", headers=HEADERS).get_data(as_text=True)
    assert "pal-chip" in text and "n-when" in text and "data-bulk-action" in text


# macros

def _render(src, **ctx):
    return render_template_string('{% from "_ui_macros.html" import stepper, essentials, check_row, fix_row, bulk_all, bulk_item, bulk_toolbar %}' + src, **ctx)


@pytest.fixture
def app_ctx():
    from base.app import create_app

    app = create_app(validate=False)
    with app.test_request_context():
        yield


def test_stepper_marks_done_active_and_pending(app_ctx):
    out = _render('{{ stepper(["A", "B", "C"], 2) }}')
    assert "Step 2 of 3" in out
    assert out.count("stepper-step done") == 1 and out.count("stepper-step active") == 1
    assert out.count('aria-current="step"') == 1
    assert "Step" not in _render('{{ stepper(["A", "B"], 1, caption=False) }}')


def test_essentials_rows_json_link_and_empty_value(app_ctx):
    out = _render('{{ essentials([("Status", "Ready"), ("Owner", "")], json_href="/x.json") }}')
    assert "<details" in out and "open" in out and 'href="/x.json"' in out and "JSON view" in out
    assert "Ready" in out and '<span class="muted">none</span>' in out
    assert "JSON view" not in _render('{{ essentials([("a", "b")]) }}')
    assert 'data-open="dlg"' in _render('{{ essentials([("a", "b")], json_dialog="dlg") }}')


def test_check_row_states_and_action(app_ctx):
    out = _render('{{ check_row("bad", "Team exists", "not found", "Open", "/t") }}')
    assert "check-row bad" in out and "bi-x-circle-fill" in out and 'href="/t"' in out and "not found" in out
    assert "<a " not in _render('{{ check_row("none", "Push", "no data") }}')


def test_fix_row_link_and_post(app_ctx):
    link = _render('{{ fix_row("App missing", "on org", "Install", href="/i") }}')
    assert 'href="/i"' in link and "<form" not in link
    post = _render('{{ fix_row("Stale", "", "Fix", post="/fix", fields={"name": "a<b"}) }}')
    assert 'method="post" action="/fix"' in post and 'value="a&lt;b"' in post


def test_bulk_macros_share_one_id(app_ctx):
    out = _render('{{ bulk_all("l") }}{{ bulk_item("l", "name", "x", "Select x") }}{{ bulk_toolbar("l", "Delete", form="f") }}')
    assert 'data-bulk-all="l"' in out and 'data-bulk-item="l"' in out and 'data-bulk-count="l"' in out
    assert 'data-bulk-action="l" disabled' in out and 'form="f"' in out and "0 selected" in out
    assert 'data-open="dlg"' in _render('{{ bulk_toolbar("l", "Delete", opens="dlg") }}')


# CSV

def test_csv_text_quotes_and_neutralises_formulas():
    from base.views.csv_export import csv_text

    rows = list(csv.reader(io.StringIO(csv_text(["a", "b"], [["x, y", "=cmd()"], [3, None], ["-5 min", "ok"]]))))
    assert rows == [["a", "b"], ["x, y", "'=cmd()"], ["3", ""], ["'-5 min", "ok"]]


def test_csv_response_headers(app_ctx):
    from base.views.csv_export import csv_response

    response = csv_response('we"ird/../name.csv', ["h"], [["v"]])
    assert response.status_code == 200 and response.mimetype == "text/csv"
    assert response.headers["Content-Disposition"] == 'attachment; filename="weird..name.csv"'
