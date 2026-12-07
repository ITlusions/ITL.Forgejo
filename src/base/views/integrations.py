"""The /manage/integrations page: filterable table of every CIIntegration, the bulk-delete dialog and the
Re-provision flyout (whose repo picker is loaded on demand from ``reprovision_repos``)."""

from flask import Response

from base import layout
from base.config.settings import ALLOWED_ORGS
from base.portal import page, require_manager, respond
from base.services import ciintegrations, org_repos
from base.views.manage_common import HELPERS, render

PHASE_FILTERS = ("Ready", "Failed", "Pending", "Deleting")


def _phase_filter(ci: dict) -> str:
    if ci.get("deleteRequested"):
        return "Deleting"
    return ci["phase"] if ci["phase"] in ("Ready", "Failed") else "Pending"


@page("integrations", "Integrations")
def render_integrations(identity: str, query: dict) -> str:
    cis = sorted(ciintegrations.list_ciintegrations(), key=lambda c: c["name"])
    strategies = sorted({ci["authStrategy"] for ci in cis if ci["authStrategy"]})
    rows = [
        {
            "url": HELPERS["account_url"](ci["namespace"], ci["name"]),
            "name": ci["name"],
            "key": f'{ci["namespace"]}|{ci["name"]}',
            "search_text": (ci["name"] + " " + layout._ci_repo_label(ci)).lower(),
            "phase_filter": _phase_filter(ci),
            "auth": ci["authStrategy"],
            "repo": layout._ci_repo_label(ci),
            "deleting": bool(ci.get("deleteRequested")),
            "phase_pill": HELPERS["phase_pill"](ci["phase"]),
            "last_reconcile": HELPERS["when"](ci["lastReconcileTime"]),
        }
        for ci in cis
    ]
    return render("integrations_page.html", rows=rows, q=query.get("q", ""), strategies=strategies, phases=PHASE_FILTERS)


def reprovision_repos():
    """HTML fragment for the Re-provision flyout: the repos each allowed org's App installation sees, with
    the ones that already have an integration or are archived shown but not selectable. Looked up when the
    flyout opens, not on every list render, because it costs GitHub calls."""
    identity = require_manager()
    if isinstance(identity, Response):
        return identity
    existing = {ci["name"] for ci in ciintegrations.list_ciintegrations()}
    groups, unreadable = [], []
    for org in sorted(ALLOWED_ORGS):
        repos = org_repos.list_org_repos(org)
        if repos is None:
            unreadable.append(org)
            continue
        if repos:
            groups.append({"org": org, "repos": [
                {"name": r["name"], "archived": r["archived"], "onboarded": f"{ciintegrations.slugify(r['name'])}-ci" in existing}
                for r in repos]})
    body = render("integrations_reprovision_repos.html", groups=groups, unreadable=unreadable,
                  repo_count=sum(len(g["repos"]) for g in groups))
    return respond(200, body, content_type="text/html")
