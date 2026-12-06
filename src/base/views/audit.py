"""Audit log page."""

from flask import render_template

from base.layout import _when
from base.portal import page
from base.services import audit

PAGE_ROWS = 200


@page("audit", "Audit log")
def render_audit(identity: str, query: dict) -> str:
    entries = [
        {"when": _when(e.get("at", "")), "who": e.get("who", ""), "action": e.get("action", ""),
         "target": e.get("target", "")}
        for e in audit.read_audit()[:PAGE_ROWS]
    ]
    return render_template("audit.html", entries=entries, max_entries=audit.AUDIT_MAX_ENTRIES)
