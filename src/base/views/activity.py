"""Reconciler activity: the run list, a run's detail page and removing finished runs."""

import html
import urllib.parse

from flask import Response, render_template, request

from base import portal
from base.layout import _app_page, _outcome_pill, _parse_ts, _when
from base.portal import page, require_manager, respond
from base.services import audit, runs

RUN_OUTCOMES = ("failed", "succeeded", "running")
LIST_LIMIT = 60
CLEAR_ALL_LIMIT = 500


def run_duration(run: dict) -> str:
    start, end = _parse_ts(run["startTime"]), _parse_ts(run["completionTime"])
    return f"{int((end - start).total_seconds())}s" if start and end else "—"


@page("activity", "Activity")
def render_activity(identity: str, query: dict) -> str:
    all_runs = runs.list_recent_reconciler_runs(limit=LIST_LIMIT)
    want = query.get("outcome", "")
    shown = [r for r in all_runs if not want or r["outcome"] == want]
    counts = {k: sum(1 for r in all_runs if r["outcome"] == k) for k in RUN_OUTCOMES}
    rows = [
        {
            "name": r["name"],
            "quoted": urllib.parse.quote(r["name"]),
            "outcome": r["outcome"],
            "outcome_pill": _outcome_pill(r["outcome"]),
            "reason": r.get("reason"),
            "started": _when(r["startTime"]),
            "duration": run_duration(r),
        }
        for r in shown
    ]
    return render_template("activity.html", rows=rows, counts=counts, total=len(all_runs), want=want)


def activity_run():
    identity = require_manager()
    if isinstance(identity, Response):
        return identity
    # The legacy router only matched "/manage/activity/run?", so the bare path was a plain 404.
    if not request.query_string:
        return respond(404, "not found")
    name = request.args.get("name", "")
    run = runs.get_reconciler_run(name)
    if run is None:
        body = render_template("activity_run_missing.html")
        return respond(404, _app_page("Reconciler run", "activity", identity, body), content_type="text/html")
    pod = f'<code>{html.escape(run["pod"])}</code> {html.escape(run["podPhase"])}' if run["pod"] else "no pod (already cleaned up)"
    attempts = f'{run["attempts"]} pod(s), {run["failedPods"]} failed' if run["attempts"] else "—"
    facts = [
        ("Outcome", _outcome_pill(run["outcome"])),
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
