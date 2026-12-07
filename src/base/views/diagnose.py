"""Diagnose and solve problems page: the shared problems list, with "Run all checks" as a re-read."""

from datetime import UTC, datetime

from flask import render_template

from base import layout
from base.portal import page
from base.services import diagnose as diagnose_service

KIND_ICONS = {
    "failed": "bi-x-circle-fill bad", "team": "bi-x-circle-fill bad", "denial": "bi-shield-exclamation bad",
    "app_missing": "bi-exclamation-triangle-fill warn", "app_unconfigured": "bi-exclamation-triangle-fill warn",
    "pending": "bi-hourglass-split warn",
}


@page("diagnose", "Diagnose and solve problems")
def render_diagnose(identity: str, query: dict) -> str:
    rechecked = query.get("refresh") == "1"
    found = diagnose_service.run_all_checks() if rechecked else diagnose_service.problems()
    rows = [{**p, "icon": KIND_ICONS.get(p["kind"], "bi-exclamation-triangle-fill warn"),
             "ago": layout._ago(p["at"]) if p.get("at") else ""} for p in found]
    checked_at = datetime.now(UTC).strftime("%H:%M:%S UTC") if rechecked else ""
    return render_template("diagnose.html", problems=rows, checked_at=checked_at)
