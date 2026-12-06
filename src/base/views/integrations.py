"""The /manage/integrations page: filterable table of every CIIntegration."""

from base import layout
from base.portal import page
from base.services import ciintegrations
from base.views.manage_common import HELPERS, render


@page("integrations", "Integrations")
def render_integrations(identity: str, query: dict) -> str:
    cis = sorted(ciintegrations.list_ciintegrations(), key=lambda c: c["name"])
    strategies = sorted({ci["authStrategy"] for ci in cis if ci["authStrategy"]})
    rows = [
        {
            "url": HELPERS["account_url"](ci["namespace"], ci["name"]),
            "name": ci["name"],
            "search_text": (ci["name"] + " " + layout._ci_repo_label(ci)).lower(),
            "phase_filter": ci["phase"] if ci["phase"] in ("Ready", "Failed") else "Pending",
            "auth": ci["authStrategy"],
            "repo": layout._ci_repo_label(ci),
            "deleting": bool(ci.get("deleteRequested")),
            "phase_pill": HELPERS["phase_pill"](ci["phase"]),
            "last_reconcile": HELPERS["when"](ci["lastReconcileTime"]),
        }
        for ci in cis
    ]
    return render("integrations_page.html", rows=rows, q=query.get("q", ""), strategies=strategies)
