"""Forgejo page: host, "Test connection" and the check list (all read-only)."""

from flask import render_template

from base import layout
from base.portal import page
from base.services import forgejo_status


@page("forgejo", "Forgejo")
def render_forgejo_status(identity: str, query: dict) -> str:
    result = forgejo_status.run_checks() if query.get("test") == "1" else forgejo_status.last_result()
    return render_template(
        "forgejo_status.html", host=forgejo_status.host(),
        checks=result["checks"] if result else [], tested_at=result["at"] if result else "",
        tested_ago=layout._ago(result["at"]) if result else "",
    )
