"""The dashboard: real tiles only, a 24 h chart, quick links to pages that exist."""

import re

from manage.support import make_cr
from snapshots import Snapshots

from base.app import create_app
from base.services import nav_counts
from base.views import dashboard

snap = Snapshots("startdash")

RUNS = [
    {"name": "recent-run", "startTime": "2026-12-06T03:55:00Z", "completionTime": "2026-12-06T03:55:30Z", "outcome": "succeeded"},
    {"name": "yesterday-run", "startTime": "2026-12-05T08:00:00Z", "completionTime": "2026-12-05T08:00:30Z", "outcome": "succeeded"},
    {"name": "last-week-run", "startTime": "2026-11-29T08:00:00Z", "completionTime": "2026-11-29T08:00:30Z", "outcome": "succeeded"},
]


def three_crs(world):
    world.crs = [
        make_cr("ready-ci", repo_name="Ready"),
        make_cr("failed-ci", repo_name="Failed", phase="Failed", message="boom"),
        make_cr("pending-ci", repo_name="Pending", phase="", audience="", reconciled=""),
    ]


def page(client, path="/manage"):
    response = client.get(path, headers={"X-Auth-Request-Email": "manager@example.test"})
    assert response.status_code == 200
    return response.get_data(as_text=True)


def tile(body, label):
    match = re.search(r'<div class="tile[^"]*">\s*<div class="tile-label">' + re.escape(label) + r'(.*?)</div>\s*<div class="tile-value">(.*?)</div>\s*<div class="tile-sub">(.*?)</div>', body, re.DOTALL)
    return match.groups() if match else None


def test_integrations_tile_counts_ready_failed_and_pending(world, client):
    three_crs(world)
    body = page(client)
    _label, value, sub = tile(body, "Integrations")
    assert value == "3" and sub == "1 ready · 1 failed · 1 pending"
    assert 'href="/manage/integrations">Open</a>' in body


def test_runner_and_identity_tiles_are_omitted_without_a_count(world, client):
    three_crs(world)
    body = page(client)
    assert tile(body, "Runners") is None and tile(body, "Identity") is None
    assert 'class="tile-label">Runners' not in body and 'class="tile-label">Identity' not in body


def test_runner_and_identity_tiles_show_the_real_count(world, client):
    three_crs(world)
    nav_counts.register_provider("runners", lambda: 9)
    nav_counts.register_provider("identity", lambda: 0)
    body = page(client)
    assert tile(body, "Runners")[1] == "9"
    assert tile(body, "Identity")[1] == "0"  # zero is a real count, not a missing one
    assert 'href="/manage/runners">Open</a>' in body and 'href="/manage/identity">Open</a>' in body


def test_a_failing_provider_drops_the_tile_instead_of_the_page(world, client):
    nav_counts.register_provider("runners", lambda: 1 / 0)
    assert tile(page(client), "Runners") is None


def test_chart_covers_the_last_24_hours_only(world, client):
    three_crs(world)
    world.runs = list(RUNS)
    body = page(client)
    assert "last 24 h" in body
    assert "recent-run" in body and "yesterday-run" in body
    assert "last-week-run" not in body
    assert 'href="/manage/activity">Activity log</a>' in body


def test_chart_empty_state_names_the_window(world, client):
    world.runs = [RUNS[2]]
    body = page(client)
    assert "No reconciler runs in the last 24 hours." in body
    assert 'class="bars"' not in body


def test_slow_runs_keep_their_colour_rule(world, client):
    world.runs = [
        {"name": f"r{i}", "startTime": f"2026-12-06T0{i}:00:00Z", "completionTime": f"2026-12-06T0{i}:00:10Z", "outcome": "succeeded"}
        for i in range(3)
    ] + [{"name": "slowpoke", "startTime": "2026-12-06T03:00:00Z", "completionTime": "2026-12-06T03:01:00Z", "outcome": "succeeded"}]
    assert 'class="bar slow"' in page(client)


def test_recently_onboarded_rows_show_name_repo_and_phase_pill(world, client):
    three_crs(world)
    body = page(client)
    section = body.split("Recently onboarded")[1].split("Quick links")[0]
    assert "ready-ci" in section and "ITlusions/Ready" in section
    assert '<span class="pill pill-green">Ready</span>' in section
    assert '<span class="pill pill-red">Failed</span>' in section


def test_edit_and_share_buttons_are_gone(world, client):
    body = page(client)
    assert ">Edit<" not in body and ">Share<" not in body and "Edit</a>" not in body


def quick_section(body):
    return body.split("Quick links")[1].split("Auth strategy")[0]


def test_quick_links_cover_the_served_pages(world, client):
    quick = quick_section(page(client))
    assert 'href="/manage/reprovision"' in quick and "Re-provision repos" in quick
    assert 'href="/manage/runners/new"' in quick and "New runner pool" in quick
    assert 'href="/manage/identity#add-binding"' in quick and "Add identity binding" in quick


def test_quick_links_skip_pages_that_do_not_exist(world, client, monkeypatch):
    monkeypatch.setattr(dashboard, "QUICK_LINKS", (
        ("Re-provision repos", "bi-arrow-repeat", ("/manage/reprovision",)),
        ("Ghost page", "bi-x", ("/manage/ghost", "/manage/ghost2#frag")),
        ("Second choice", "bi-x", ("/manage/ghost", "/manage/reprovision?x=1")),
    ))
    quick = quick_section(page(client))
    assert "Ghost page" not in quick
    assert 'href="/manage/reprovision?x=1">' in quick and "Second choice" in quick  # first existing candidate wins


def test_quick_links_ignore_post_only_routes(world, monkeypatch):
    app = create_app(validate=False)
    nav_counts.reset()
    app.add_url_rule("/manage/post-only", "post_only", lambda: "x", methods=["POST"])
    monkeypatch.setattr(dashboard, "QUICK_LINKS", (("Post only", "bi-x", ("/manage/post-only",)),))
    assert "Post only" not in quick_section(page(app.test_client()))


def test_needs_attention_still_comes_from_the_shared_feed(world, client):
    three_crs(world)
    body = page(client)
    assert "Needs attention (" in body and "failed-ci" in body and "Diagnose" in body


def test_dashboard_page_digests(world, client):
    three_crs(world)
    world.runs = list(RUNS)
    snap.check(page(client), html=True)
    world.crs = []
    world.runs = []
    snap.check(page(client), html=True)
