"""Diagnose and solve problems: the one shared problems source.

``problems()`` reads the integrations, the GitHub App installation state and (when that module offers it) the
registry denials, and returns plain dicts. The page renders them; the bell, Overview and badges can call the same
function so every surface agrees. Reading is all it does: "Run all checks" drops the caches and calls it again.

Each problem::

    kind         failed | team | app_missing | app_unconfigured | pending | denial
    title        who or what (integration name, org login, ...)
    detail       what is wrong, from the real source text
    action       Diagnose | Install | Open | Set up
    href         where the action goes
    integration  CIIntegration name, or "" when the problem is not about one integration
    at           the source's own timestamp, or ""
"""

import re

from base import layout
from base.config.settings import ALLOWED_ORGS
from base.services import access_failures, ciintegrations, github_app
from base.services.credentials import github_app_configured

_TEAM_NOT_FOUND = re.compile(r"team\b.*\b(not found|does not exist|404)", re.IGNORECASE | re.DOTALL)
DETAIL_LIMIT = 200


def _integration_problems(cis: list) -> list:
    out = []
    for ci in sorted(cis, key=lambda c: c["name"]):
        if ci.get("deleteRequested"):
            continue  # a deletion in progress is not a fault
        href_diag = layout._account_url(ci["namespace"], ci["name"], "diagnose")
        if ci["phase"] == "Failed":
            message = (ci.get("message") or "").strip() or "reconcile failed"
            kind = "team" if _TEAM_NOT_FOUND.search(message) else "failed"
            out.append({"kind": kind, "title": ci["name"], "detail": message[:DETAIL_LIMIT], "action": "Diagnose",
                        "href": href_diag, "integration": ci["name"], "at": ci.get("lastReconcileTime", "")})
        elif ci["phase"] != "Ready":
            out.append({"kind": "pending", "title": ci["name"], "detail": "Pending first reconcile", "action": "Open",
                        "href": layout._account_url(ci["namespace"], ci["name"]), "integration": ci["name"],
                        "at": ci.get("age", "")})
    return out


def _app_problems(cis: list) -> list:
    if not github_app_configured():
        return [{"kind": "app_unconfigured", "title": "GitHub App", "detail": "Not configured yet: nothing is onboarded automatically",
                 "action": "Set up", "href": "/setup", "integration": "", "at": ""}]
    # Allowed orgs plus the org of every GitHub-backed integration: an integration for an org the App is
    # not installed on cannot be reconciled, even when that org is not in allowedOrgs.
    wanted = {org: [] for org in sorted(ALLOWED_ORGS)}
    for ci in cis:
        if ci.get("repoProvider") == "github" and ci.get("repoOrg"):
            wanted.setdefault(ci["repoOrg"], []).append(ci["name"])
    out = []
    for org, names in wanted.items():
        if github_app.installation(org)["state"] is not False:
            continue  # installed, or unknown: unknown is not reported as a problem
        detail = "GitHub App not installed on this org"
        if names:
            detail += f" ({len(names)} integration{'s' if len(names) != 1 else ''} use it)"
        out.append({"kind": "app_missing", "title": org, "detail": detail, "action": "Install",
                    "href": github_app.install_href(org), "integration": "", "at": ""})
    return out


def _denial_problems() -> list:
    """Registry denials, once the access-failures area provides ``list_failures``. Never guess an integration:
    only entries that name one become problems. Anything unreadable simply yields none."""
    fetch = getattr(access_failures, "list_failures", None)
    if not callable(fetch):
        return []
    try:
        entries = fetch()
        if isinstance(entries, tuple):  # (entries, error)
            entries = entries[0]
        entries = list(entries or [])
    except Exception:  # noqa: BLE001 - a missing source must not hide the other problems
        return []
    latest: dict = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        name = (entry.get("integration") or "").strip()
        if not name:
            continue
        when = str(entry.get("at") or entry.get("when") or "")
        if name not in latest or when > latest[name][0]:
            latest[name] = (when, entry)
    out = []
    for name, (when, entry) in sorted(latest.items()):
        error = str(entry.get("error") or entry.get("message") or "registry access denied")[:DETAIL_LIMIT]
        out.append({"kind": "denial", "title": name, "detail": error, "action": "Diagnose",
                    "href": "/manage/access-failures", "integration": name, "at": when})
    return out


def problems() -> list:
    """Every current problem across integrations, the GitHub App and the registry. Order: integration
    faults, then the App, then registry denials."""
    cis = ciintegrations.list_ciintegrations()
    return _integration_problems(cis) + _app_problems(cis) + _denial_problems()


def run_all_checks() -> list:
    """Re-read every source (drops the GitHub caches first) and return the fresh problem list."""
    github_app.refresh()
    return problems()
