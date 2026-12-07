"""The /manage landing page: summary tiles, reconciler run bars, attention list, recent integrations."""

from datetime import UTC, datetime

from flask import current_app

from base import layout
from base.portal import page
from base.services import ciintegrations, nav_counts, runs
from base.views.manage_common import HELPERS, display_name, render

BAR_MIN_HEIGHT_PERCENT = 8
RUNS_SHOWN = 30  # no longer used by the dashboard itself; other pages import it
RUNS_WINDOW_HOURS = 24
SECONDS_PER_DAY = 86400
RECENT_COUNT = 5
# (label, icon, candidate paths): the first path the app serves is used, none means no link. The runner pool
# and identity binding pages are built by other areas, so their entry points are looked up, not assumed.
QUICK_LINKS = (
    ("Re-provision repos", "bi-arrow-repeat", ("/manage/reprovision",)),
    ("New runner pool", "bi-cpu", ("/manage/runners/new",)),
    # The identity page has no page of its own for a new binding; the Add binding flyout lives on the list.
    ("Add identity binding", "bi-person-badge", ("/manage/identity#add-binding",)),
)


def _run_durations(run_list: list) -> list:
    durations = []
    for run in run_list:
        start, end = layout._parse_ts(run["startTime"]), layout._parse_ts(run["completionTime"])
        # A failed Job never gets a completionTime - only a genuinely running one is measured up to
        # now; otherwise the duration is unknown and drawn as a stub.
        if start and not end and run["outcome"] == "running":
            end = datetime.now(UTC)
        durations.append(max(1, int((end - start).total_seconds())) if start and end else 0)
    return durations


SLOW_FACTOR = 1.5     # a run longer than this many times the baseline is "slow" (orange)
STALLED_FACTOR = 4.0  # a run still going after this many times the baseline is "stalled" (blue)
BASELINE_MIN_RUNS = 3  # fewer finished runs than this and there is no baseline to compare against


def _baseline(run_list: list, durations: list) -> int:
    """Median duration of the succeeded runs shown, in seconds; 0 when there are too few to judge."""
    ok = sorted(d for run, d in zip(run_list, durations) if run["outcome"] == "succeeded" and d)
    return ok[len(ok) // 2] if len(ok) >= BASELINE_MIN_RUNS else 0


def _run_state(outcome: str, duration: int, baseline: int) -> str:
    """Bar colour: succeeded (green, ""), failed (red), running (yellow), slow (orange: ran longer than
    the baseline) or stalled (blue: still running far past the baseline)."""
    if outcome == "failed":
        return "failed"
    if baseline and duration:
        if outcome == "running" and duration > STALLED_FACTOR * baseline:
            return "stalled"
        if duration > SLOW_FACTOR * baseline:
            return "slow"
    return "" if outcome == "succeeded" else outcome


def _run_bars(run_list: list) -> list:
    durations = _run_durations(run_list)
    baseline = _baseline(run_list, durations)
    longest = max(max(durations, default=1), 1)
    bars = []
    for run, duration in zip(run_list, durations):
        state = _run_state(run["outcome"], duration, baseline)
        label = state or run["outcome"]
        bars.append({
            "css_class": state,
            "height": max(BAR_MIN_HEIGHT_PERCENT, round(100 * duration / longest)) if duration else BAR_MIN_HEIGHT_PERCENT,
            "title": f'{run["name"]} - {label}, {f"{duration}s" if duration else "duration unknown"}'
                     + (f" (baseline {baseline}s)" if baseline else ""),
        })
    return bars


def _strategy_rows(cis: list, total: int) -> list:
    counts = {}
    for ci in cis:
        key = ci["authStrategy"] or "unset"
        counts[key] = counts.get(key, 0) + 1
    return [
        {"name": name, "count": count, "percent": round(100 * count / total)}
        for name, count in sorted(counts.items(), key=lambda kv: -kv[1])
    ]


def run_chart_context() -> dict:
    """The reconciler-run chart over the last RUNS_WINDOW_HOURS hours, oldest bar first. Shared by the
    dashboard and the Overview monitoring tab so both draw the same window."""
    run_list = list(reversed(runs.list_reconciler_runs_since(RUNS_WINDOW_HOURS, now=datetime.now(UTC))))
    return {
        "bars": _run_bars(run_list),
        "oldest_run_ago": layout._ago(run_list[0]["startTime"]) if run_list and run_list[0]["startTime"] else "",
        "window_hours": RUNS_WINDOW_HOURS,
    }


def _count_tile(key: str, label: str, sub: str, href: str) -> dict | None:
    """A tile for an area that is not part of the core receiver (runners, identity). No count, no tile:
    a made-up number would be worse than a missing tile."""
    count = nav_counts.count_for(key)
    return None if count is None else {"label": label, "value": count, "sub": sub, "href": href}


def _quick_links() -> list:
    """Shortcuts, only to pages this build really serves (matched against the URL map)."""
    registered = {rule.rule for rule in current_app.url_map.iter_rules() if "GET" in (rule.methods or ())}
    links = []
    for label, icon, candidates in QUICK_LINKS:
        href = next((path for path in candidates if path.split("?", 1)[0].split("#", 1)[0] in registered), "")
        if href:
            links.append({"label": label, "icon": icon, "href": href})
    return links


@page("dashboard", "Dashboard")
def render_dashboard(identity: str, query: dict) -> str:
    cis = ciintegrations.list_ciintegrations()
    total = len(cis)
    ready = [ci for ci in cis if ci["phase"] == "Ready"]
    failed = [ci for ci in cis if ci["phase"] == "Failed"]
    pending = total - len(ready) - len(failed)
    last = max((ci["lastReconcileTime"] for ci in cis if layout._parse_ts(ci["lastReconcileTime"])),
               key=lambda ts: layout._parse_ts(ts), default="")
    recent = sorted(cis, key=lambda c: c["age"] or "", reverse=True)[:RECENT_COUNT]

    tiles = [{"label": "Integrations", "value": total, "href": "/manage/integrations",
              "sub": f"{len(ready)} ready · {len(failed)} failed · {pending} pending" if total else "none yet"}]
    tiles += [t for t in (
        _count_tile("runners", "Runners", "registered", "/manage/runners"),
        _count_tile("identity", "Identity", "bindings", "/manage/identity"),
    ) if t]

    return render(
        "dashboard_page.html",
        greeting_name=display_name(identity),
        tiles=tiles,
        failed_count=len(failed),
        last_reconcile_short=layout._ago(last, short=True),
        attention=layout._attention_items(cis),
        recent=[
            {"href": HELPERS["account_url"](ci["namespace"], ci["name"]), "name": ci["name"],
             "label": layout._ci_repo_label(ci), "phase": ci["phase"], "when": HELPERS["when"](ci["age"])}
            for ci in recent
        ],
        strategies=_strategy_rows(cis, total),
        quick_links=_quick_links(),
        **run_chart_context(),
    )
