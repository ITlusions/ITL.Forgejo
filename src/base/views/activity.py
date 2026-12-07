"""Reconciler activity: the run list, a run's detail page and removing finished runs."""

import html
import urllib.parse
from datetime import UTC, timedelta

from flask import Response, render_template, request

from base import layout, portal
from base.layout import _app_page, _parse_ts, _when
from base.portal import page, require_manager, respond
from base.services import audit, runs
from base.views.csv_export import csv_response
from base.views.dashboard import _baseline, _run_durations, _run_state

RUN_OUTCOMES = ("failed", "succeeded", "running")
LIST_LIMIT = 60
# The typical-run baseline looks at this many of the newest runs, as the Dashboard always did.
RUNS_SHOWN = 30
CLEAR_ALL_LIMIT = 500

# The Dashboard's run-bar state decides the colour, so a run reads the same on both pages.
# state -> (pill tone, icon)
RUN_TONES = {
    "": ("green", "bi-check-circle-fill"),
    "failed": ("red", "bi-x-circle-fill"),
    "running": ("amber", "bi-arrow-repeat"),
    "slow": ("orange", "bi-hourglass-split"),
    "stalled": ("blue", "bi-pause-circle-fill"),
}


def run_duration(run: dict) -> str:
    start, end = _parse_ts(run["startTime"]), _parse_ts(run["completionTime"])
    return f"{int((end - start).total_seconds())}s" if start and end else "—"


def run_status(outcome: str, state: str, duration: int, baseline: int) -> dict:
    """Pill label, tone, icon and the 'Ns vs Ns baseline' note for one run."""
    if state == "stalled":
        label = "Stalled"
    elif state == "slow":
        label = "Running, slow" if outcome == "running" else "Succeeded, slow"
    else:
        label = outcome.capitalize()
    tone, icon = RUN_TONES[state]
    note = f"{duration}s vs {baseline}s baseline" if baseline and duration and outcome != "failed" else ""
    return {"label": label, "tone": tone, "icon": icon, "note": note}


def run_status_html(status: dict) -> str:
    """The same pill as the status_pill macro, for values that are passed on as ready markup."""
    return (f'<span class="pill pill-{status["tone"]}"><i class="bi {status["icon"]}" aria-hidden="true"></i>'
            f'{html.escape(status["label"])}</span>')


OPERATION = "Reconcile integrations"
DEFAULT_SPAN = "24h"
# key -> (label, seconds or None for "everything the cluster still keeps")
SPANS = {
    "1h": ("Last hour", 3600),
    "6h": ("Last 6 hours", 6 * 3600),
    "24h": ("Last 24 hours", 24 * 3600),
    "7d": ("Last 7 days", 7 * 24 * 3600),
    "all": ("All kept runs", None),
}


def _activity_url(outcome: str, span: str, path: str = "/manage/activity") -> str:
    params = {}
    if outcome:
        params["outcome"] = outcome
    if span != DEFAULT_SPAN:
        params["span"] = span
    return path + ("?" + urllib.parse.urlencode(params) if params else "")


def _collect(query: dict) -> dict:
    """The runs the page and the CSV export both show: the timespan is applied here, on the
    start time of each Job (runs.py only knows "the last N"), then the outcome filter."""
    span = query.get("span", DEFAULT_SPAN)
    if span not in SPANS:
        span = DEFAULT_SPAN
    want = query.get("outcome", "")
    all_runs = runs.list_recent_reconciler_runs(limit=LIST_LIMIT)
    seconds = SPANS[span][1]
    if seconds is None:
        in_span = all_runs
    else:
        cutoff = layout.datetime.now(UTC) - timedelta(seconds=seconds)
        # A Job without a start time has not started yet: it is as recent as it gets, so it stays.
        in_span = [r for r in all_runs if (_parse_ts(r["startTime"]) or cutoff) >= cutoff]
    shown = [r for r in in_span if not want or r["outcome"] == want]
    # The baseline is the typical succeeded run among the most recent ones, as on the Dashboard.
    recent = all_runs[:RUNS_SHOWN]
    baseline = _baseline(recent, _run_durations(recent))
    durations = dict(zip((r["name"] for r in shown), _run_durations(shown)))
    rows = [
        {
            "name": r["name"],
            "quoted": urllib.parse.quote(r["name"]),
            "operation": OPERATION,
            "outcome": r["outcome"],
            "status": run_status(r["outcome"], _run_state(r["outcome"], durations[r["name"]], baseline),
                                 durations[r["name"]], baseline),
            "reason": r.get("reason"),
            "started": _when(r["startTime"]),
            "started_raw": r["startTime"],
            "finished_raw": r["completionTime"],
            "duration": run_duration(r),
        }
        for r in shown
    ]
    return {
        "rows": rows, "want": want, "span": span, "span_label": SPANS[span][0],
        "counts": {k: sum(1 for r in in_span if r["outcome"] == k) for k in RUN_OUTCOMES},
        "total": len(in_span), "hidden": len(all_runs) - len(in_span),
    }


@page("activity", "Activity log")
def render_activity(identity: str, query: dict) -> str:
    data = _collect(query)
    return render_template(
        "activity.html", spans=[(key, label) for key, (label, _s) in SPANS.items()],
        href=_activity_url, csv_href=_activity_url(data["want"], data["span"], "/manage/activity.csv"), **data)


def activity_csv():
    """Export to CSV: the same filtered list the page shows (outcome and timespan)."""
    identity = require_manager()
    if isinstance(identity, Response):
        return identity
    data = _collect(request.args.to_dict())
    rows = [
        (OPERATION, r["name"], r["status"]["label"], r["outcome"], r["started_raw"], r["finished_raw"],
         r["duration"] if r["duration"] != "—" else "", r["reason"] or "")
        for r in data["rows"]
    ]
    return csv_response("ci-onboarding-activity.csv",
                        ["operation", "run", "status", "outcome", "started", "finished", "duration", "reason"], rows)

def activity_run():
    identity = require_manager()
    if isinstance(identity, Response):
        return identity
    # Only "/manage/activity/run?..." is a page; the bare path is a plain 404.
    if not request.query_string:
        return respond(404, "not found")
    name = request.args.get("name", "")
    run = runs.get_reconciler_run(name)
    if run is None:
        body = render_template("activity_run_missing.html")
        return respond(404, _app_page("Reconciler run", "activity", identity, body), content_type="text/html")
    recent = runs.list_recent_reconciler_runs(limit=RUNS_SHOWN)
    baseline = _baseline(recent, _run_durations(recent))
    duration = _run_durations([run])[0]
    status = run_status(run["outcome"], _run_state(run["outcome"], duration, baseline), duration, baseline)
    pod = f'<code>{html.escape(run["pod"])}</code> {html.escape(run["podPhase"])}' if run["pod"] else "no pod (already cleaned up)"
    attempts = f'{run["attempts"]} pod(s), {run["failedPods"]} failed' if run["attempts"] else "—"
    facts = [
        ("Outcome", run_status_html(status) + (f' <span class="muted small">{html.escape(status["note"])}</span>' if status["note"] else "")),
        ("Started", _when(run["startTime"])),
        ("Finished", _when(run["completionTime"]) if run["completionTime"] else "—"),
        ("Duration", run_duration(run)),
        ("Pod", pod),
        ("Result", html.escape(run["exit"] or ", ".join(run["conditions"]) or "—")),
        ("Attempts", attempts),
        ("Why it stopped", html.escape(run["message"] or "—")),
    ]
    body = render_template("activity_run.html", name=name, run=run, facts=facts,
                           log_lines=run["logs"].splitlines(), tail_lines=runs.RUN_LOG_TAIL_LINES)
    return respond(200, _app_page("Reconciler run", "activity", identity, body), content_type="text/html")


def activity_delete(clear_all: bool):
    identity = require_manager()
    if isinstance(identity, Response):
        return identity
    names = [n.strip() for n in portal.read_form_multi("name") if n.strip()]
    if clear_all:
        names = [r["name"] for r in runs.list_recent_reconciler_runs(limit=CLEAR_ALL_LIMIT) if r["outcome"] != "running"]
    # The service itself refuses running Jobs and Jobs without the reconciler label.
    deleted, skipped = runs.delete_reconciler_runs(names)
    if deleted:
        audit.append_audit(identity, "Removed reconciler runs", ", ".join(deleted)[:200])
    flash = f"removed {len(deleted)} run{'s' if len(deleted) != 1 else ''}" if deleted else "nothing removed"
    if skipped:
        flash += f" - skipped {len(skipped)} (still running, already gone, or not a reconciler run)"
    return portal.show("activity", flash=flash)
