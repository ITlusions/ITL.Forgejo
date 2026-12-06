"""The /manage landing page: summary tiles, reconciler run bars, attention list, recent integrations."""

from datetime import UTC, datetime

from base import layout
from base.portal import page
from base.services import ciintegrations, runs
from base.views.manage_common import HELPERS, display_name, render

BAR_MIN_HEIGHT_PERCENT = 8
RUNS_SHOWN = 30
RECENT_COUNT = 5
SECONDS_PER_DAY = 86400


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


@page("dashboard", "Dashboard")
def render_dashboard(identity: str, query: dict) -> str:
    cis = ciintegrations.list_ciintegrations()
    total = len(cis)
    ready = [ci for ci in cis if ci["phase"] == "Ready"]
    failed = [ci for ci in cis if ci["phase"] == "Failed"]
    week_ago = datetime.now(UTC).timestamp() - 7 * SECONDS_PER_DAY
    new_this_week = sum(
        1 for ci in cis if layout._parse_ts(ci["age"]) and layout._parse_ts(ci["age"]).timestamp() > week_ago
    )
    last = max((ci["lastReconcileTime"] for ci in cis if layout._parse_ts(ci["lastReconcileTime"])),
               key=lambda ts: layout._parse_ts(ts), default="")

    run_list = list(reversed(runs.list_recent_reconciler_runs(limit=RUNS_SHOWN)))
    recent = sorted(cis, key=lambda c: c["age"] or "", reverse=True)[:RECENT_COUNT]

    return render(
        "dashboard_page.html",
        greeting_name=display_name(identity),
        total=total,
        new_this_week_text=f"+{new_this_week} this week" if new_this_week else "none new this week",
        ready_count=len(ready),
        ready_percent_text=f"{round(100 * len(ready) / total)}% of total" if total else "no integrations yet",
        failed_count=len(failed),
        failed_sub=failed[0]["name"] if failed else "nothing failing",
        last_reconcile_short=layout._ago(last, short=True),
        bars=_run_bars(run_list),
        oldest_run_ago=layout._ago(run_list[0]["startTime"]) if run_list else "",
        attention=layout._attention_items(cis),
        recent=[
            {"href": HELPERS["account_url"](ci["namespace"], ci["name"]), "label": layout._ci_repo_label(ci),
             "when": HELPERS["when"](ci["age"])}
            for ci in recent
        ],
        strategies=_strategy_rows(cis, total),
    )
