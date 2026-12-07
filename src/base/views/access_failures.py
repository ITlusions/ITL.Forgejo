"""Access failures page: the failures table when a source exists, otherwise the truthful empty state."""

from flask import render_template

from base.portal import page
from base.services import access_failures as access_failures_service

# Importing the service registers the sidebar badge provider; named here to keep that import explicit.
SERVICES = (access_failures_service,)


@page("access_failures", "Access failures")
def render_access_failures(identity: str, query: dict) -> str:
    svc = access_failures_service
    return render_template("access_failures.html", failures=svc.list_failures(24),
                           source_available=svc.SOURCE_AVAILABLE, missing=svc.MISSING_SOURCE,
                           how_to_enable=svc.HOW_TO_ENABLE)