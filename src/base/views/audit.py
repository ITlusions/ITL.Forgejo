"""Audit log page and its CSV export."""

from flask import Response, render_template

from base.layout import _when
from base.portal import page, require_manager
from base.services import audit
from base.views.csv_export import csv_response

PAGE_ROWS = 200


@page("audit", "Audit log")
def render_audit(identity: str, query: dict) -> str:
    all_entries = audit.read_audit()
    entries = [
        {"when": _when(e.get("at", "")), "who": e.get("who", ""), "action": e.get("action", ""),
         "target": e.get("target", "")}
        for e in all_entries[:PAGE_ROWS]
    ]
    return render_template("audit.html", entries=entries, max_entries=audit.AUDIT_MAX_ENTRIES,
                           total=len(all_entries), page_rows=PAGE_ROWS)


def audit_csv():
    """Every kept entry, newest first (the page itself shows only the latest PAGE_ROWS)."""
    identity = require_manager()
    if isinstance(identity, Response):
        return identity
    rows = [(e.get("at", ""), e.get("who", ""), e.get("action", ""), e.get("target", "")) for e in audit.read_audit()]
    return csv_response("ci-onboarding-audit.csv", ["when", "who", "action", "target"], rows)
