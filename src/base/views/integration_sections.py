"""The sections of one integration page (/manage/accounts?ns=&name=&tab=): which exist, and the data each shows.

Data owned by other areas (access failures, identity bindings) is reached through the small interfaces
those areas implement. Every call here is defensive: a missing function, an exception or a malformed row
reads as "no data", never as an error page and never as an invented value.
"""

import re
from datetime import UTC, datetime
from importlib import import_module

from base import layout
from base.config.settings import DEFAULT_TEAM_NAME
from base.services import audit, ciintegrations, org_repos, runs
from base.views.dashboard import RUNS_SHOWN, _baseline, _run_durations, _run_state

# (key, label, bootstrap icon, group heading in the integration's own sidebar). The keys are the ?tab= values;
# the first four predate the sidebar and keep their meaning.
SECTIONS = [
    ("overview", "Overview", "bi-info-circle", ""),
    ("activity", "Activity log", "bi-clock-history", ""),
    ("iam", "Access control (IAM)", "bi-people", ""),
    ("diagnose", "Diagnose and solve problems", "bi-heart-pulse", ""),
    ("edit", "Configuration", "bi-sliders", "Settings"),
    ("repo", "Repositories", "bi-folder2", "Settings"),
    ("identity", "Identity", "bi-person-badge", "Settings"),
    ("properties", "Properties", "bi-list-ul", "Settings"),
    ("failures", "Access failures", "bi-shield-exclamation", "Monitoring"),
    ("workflow", "Test workflow", "bi-play-circle", "Automation"),
]
SECTION_KEYS = tuple(s[0] for s in SECTIONS)
SECTION_LABELS = {s[0]: s[1] for s in SECTIONS}

FAILURE_HOURS = 24
RUNS_CHECKED_FOR_MENTION = 6
RECENT_ACTIVITY_ROWS = 5
AUDIT_ROWS_SHOWN = 20
PUSH_OPERATION = "docker push"
PULL_OPERATION = "docker pull"


# -- other areas' data, defensively ---------------------------------------------------------------

def _call(module: str, function: str, *args, **kwargs):
    """The result of ``base.services.<module>.<function>(...)``, or None when it does not exist or raises."""
    try:
        fn = getattr(import_module(f"base.services.{module}"), function, None)
        return fn(*args, **kwargs) if callable(fn) else None
    except Exception:  # noqa: BLE001 - another area's source must never take this page down
        return None


def _dict_rows(rows) -> list | None:
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else None


def failures_for(name: str, hours: int = FAILURE_HOURS) -> list | None:
    """Registry denials of this integration in the last ``hours``; None when the source is not available."""
    return _dict_rows(_call("access_failures", "list_failures", hours=hours, integration=name))


def last_result_for(name: str, operation: str) -> dict | None:
    result = _call("access_failures", "last_result", name, operation)
    return result if isinstance(result, dict) else None


def bindings_for(name: str) -> list:
    return _dict_rows(_call("identity", "bindings_for_integration", name)) or []


def when_text(value) -> str:
    """Relative time for an ISO string or epoch seconds; an unparseable string is shown as it is."""
    if isinstance(value, bool) or value in (None, ""):
        return "—"
    if isinstance(value, (int, float)):
        value = datetime.fromtimestamp(value, UTC).isoformat()
    text = str(value)
    ago = layout._ago(text)
    return text if ago == "—" else ago


# -- overview ---------------------------------------------------------------------------------------

def overview_extra(name: str, status: dict) -> dict:
    """The "push failed from CI" alert (only when the registry source reports a denial) and the recent
    activity rows that need no cluster call: the CR's own last reconcile."""
    failures = failures_for(name) or []
    latest = failures[0] if failures else None
    recent = []
    if status.get("lastReconcileTime"):
        phase = status.get("phase") or "Pending"
        recent.append({"operation": "Reconcile", "status": layout._phase_pill(phase), "time": when_text(status["lastReconcileTime"]),
                       "title": status["lastReconcileTime"]})
    return {
        "failure": ({"when": when_text(latest.get("when")), "error": str(latest.get("error") or ""),
                     "operation": str(latest.get("operation") or "")} if latest else None),
        "recent": recent[:RECENT_ACTIVITY_ROWS],
    }


# -- repositories and access control ------------------------------------------------------------------

def repositories_context(spec: dict, current_repos: list) -> dict:
    """The repos this identity covers, plus the org's other repos for the Add-a-repo dropdown. The dropdown
    is only offered for GitHub repos (the App lists those); on a failed lookup the page falls back to typing."""
    org = spec.get("repoOrg", "")
    options, lookup_failed = [], False
    if spec.get("repoProvider", "github") == "github" and org:
        listed = org_repos.list_org_repos(org)
        if listed is None:
            lookup_failed = True
        else:
            options = [r for r in listed if r["name"] not in current_repos]
    access = spec.get("accessLevel", "write")
    return {
        "covered": [{"name": r, "access": access, "last": len(current_repos) == 1} for r in current_repos],
        "org_repos": options, "lookup_failed": lookup_failed,
        "is_oidc": spec.get("authStrategy") in ciintegrations.OIDC_STRATEGIES,
        "repo_org": org, "auth_strategy": spec.get("authStrategy", ""),
    }


def iam_context(ns: str, name: str, spec: dict, current_repos: list, account_url) -> dict:
    """Role assignments: which OIDC identities cover this integration's repo(s), each removable, plus the
    existing ways to give another identity access."""
    all_cis = ciintegrations.list_ciintegrations()
    is_oidc = spec.get("authStrategy") in ciintegrations.OIDC_STRATEGIES
    access = spec.get("accessLevel", "write")
    # This identity's own repositories. One access level covers all of them; the last one cannot be removed,
    # because an identity without repositories would become org-wide.
    own = [{"repo": repo, "level": access, "removable": is_oidc and len(current_repos) > 1} for repo in current_repos]
    # Every OTHER identity that can act on one of those repositories, one row per identity.
    others = []
    for ci in sorted(all_cis, key=lambda c: c["name"]):
        if (ci["namespace"], ci["name"]) == (ns, name) or ci["authStrategy"] not in ciintegrations.OIDC_STRATEGIES:
            continue
        covered = ci["repoNames"] or ([ci["repoName"]] if ci["repoName"] else [])
        shared = [repo for repo in current_repos if repo in covered]
        if shared:
            others.append({
                "name": ci["name"], "ns": ci["namespace"], "auth": ci["authStrategy"], "level": ci.get("accessLevel", "write"),
                "url": account_url(ci["namespace"], ci["name"], "iam"), "total": len(covered), "phase": ci.get("phase", ""),
                "repos": [{"repo": repo, "removable": len(covered) > 1} for repo in shared],
            })
    grantable = sorted(
        (ci for ci in all_cis if (ci["namespace"], ci["name"]) != (ns, name) and ci["authStrategy"] in ciintegrations.OIDC_STRATEGIES),
        key=lambda c: c["name"],
    )
    return {"own": own, "others": others, "is_oidc": is_oidc, "access": access, "repo_org": spec.get("repoOrg", ""),
            "grantable": grantable, "current_repos": current_repos, "can_grant": bool(current_repos and grantable)}


# -- identity, properties, access failures ---------------------------------------------------------------

def identity_context(name: str) -> dict:
    bindings = bindings_for(name)
    return {"bindings": [{
        "name": str(b.get("name") or ""), "mode": str(b.get("mode") or ""), "audience": str(b.get("audience") or ""),
        "subject": str(b.get("subject") or ""), "target": str(b.get("target") or ""), "state": str(b.get("state") or ""),
        # A link only when it stays inside the portal: the rows come from another area's code.
        "url": str(b["url"]) if str(b.get("url") or "").startswith("/manage/") else "",
    } for b in bindings]}


def properties_context(cr: dict) -> dict:
    meta, spec, status = cr.get("metadata", {}), cr.get("spec", {}), cr.get("status", {})
    flags = [k for k in ("configureGithub", "configureForgejo", "skipReadAccess") if spec.get(k)]
    rows = [
        ("Namespace", meta.get("namespace", "")), ("Name", meta.get("name", "")),
        ("Created", when_text(meta.get("creationTimestamp", ""))), ("Client ID", spec.get("clientId", "")),
        ("Org", spec.get("org", "")), ("Repo provider", spec.get("repoProvider", "")), ("Repo org", spec.get("repoOrg", "")),
        ("Repo", layout._ci_repo_label({"repoOrg": spec.get("repoOrg", ""), "repoName": spec.get("repoName"),
                                         "repoNames": spec.get("repoNames")})),
        ("Bot user", spec.get("forgejoUsername", "")), ("Auth strategy", spec.get("authStrategy", "")),
        ("Team", spec.get("teamName", "")), ("Scope", spec.get("scope", "")), ("Access level", spec.get("accessLevel", "write")),
        ("Flags set", ", ".join(flags)), ("Audience", status.get("audience", "")), ("Read audience", status.get("readAudience", "")),
    ]
    return {"properties": rows}


def failure_source() -> tuple:
    """(usable, reason): whether the registry access-failure source can say anything at all. The owning area
    flags a source it does not have (SOURCE_AVAILABLE = False); an empty list from it then means "cannot see",
    not "nothing failed"."""
    try:
        module = import_module("base.services.access_failures")
    except Exception:  # noqa: BLE001 - area not present
        return False, ""
    if not callable(getattr(module, "list_failures", None)):
        return False, ""
    if getattr(module, "SOURCE_AVAILABLE", True) is False:
        return False, str(getattr(module, "MISSING_SOURCE", "") or "")
    return True, ""


def failures_context(name: str) -> dict:
    usable, reason = failure_source()
    failures = failures_for(name) if usable else None
    return {
        "available": failures is not None, "hours": FAILURE_HOURS, "unavailable_reason": reason,
        "failures": [{"when": when_text(f.get("when")), "operation": str(f.get("operation") or ""), "run": str(f.get("run") or ""),
                      "error": str(f.get("error") or "")} for f in (failures or [])],
    }


# -- diagnose ------------------------------------------------------------------------------------------------

def registry_checks(name: str) -> list:
    """Push and read results straight from the access-failure source; "no data" when it has nothing."""
    out = []
    usable, _reason = failure_source()
    for label, operation in (("Push (write:package)", PUSH_OPERATION), ("Read (read:package)", PULL_OPERATION)):
        result = last_result_for(name, operation) if usable else None
        if result is None:
            reason = ("no registry request recorded for this integration" if usable
                      else "the registry access-failure source is not available")
            out.append({"state": "none", "label": label, "value": f"no data: {reason}"})
        elif result.get("error"):
            out.append({"state": "bad", "label": label, "value": str(result["error"]), "error": str(result["error"])})
        else:
            out.append({"state": "ok", "label": label, "value": f"succeeded · {when_text(result.get('when'))}"})
    return out


def suggested_fixes(checks: list, spec: dict, status: dict, team_confirmed: bool) -> list:
    """Fixes that follow from the check results above; each is a plain consequence of a real value."""
    fixes = []
    team = spec.get("teamName") or DEFAULT_TEAM_NAME
    for check in checks:
        error = check.get("error", "")
        if check["label"].startswith("Push") and ("write_package" in error or "403" in error):
            fixes.append({"title": "The identity has no write on this package",
                          "detail": f"Check that team {team} has write access, or set accessLevel to write."})
        if check["label"].startswith("Read") and ("read_package" in error or "403" in error):
            fixes.append({"title": "The identity has no read on this package",
                          "detail": f"Check that team {team} has read access, or that skipReadAccess is not set."})
    if status.get("phase") == "Failed":
        fixes.append({"title": "The last reconcile failed", "detail": status.get("message") or "The reconciler reported no message."})
    if status.get("phase") == "Ready" and not team_confirmed:
        fixes.append({"title": "Team membership not confirmed", "detail": "The last reconcile did not report the bot joining its team; it re-checks on its next run."})
    return fixes


# -- activity ---------------------------------------------------------------------------------------------------

_TARGET_NAME = re.compile(r"[^\s:]+")


def audit_target_name(target: str) -> str:
    """The integration an audit entry is about: its target starts with the integration name (the handlers write
    ``name``, ``name: changes`` or ``name -> repo``). Entries that start with anything else, such as an org/repo
    from a re-provision, are not attributed."""
    match = _TARGET_NAME.match((target or "").strip())
    return match.group(0) if match else ""


def run_mentions(run_name: str, integration: str) -> bool | None:
    """Whether the run's log tail names this integration; None when the log cannot be read."""
    try:
        run = runs.get_reconciler_run(run_name)
    except Exception:  # noqa: BLE001 - optional decoration
        return None
    logs = (run or {}).get("logs") or ""
    if not logs or logs.startswith("(logs unavailable"):
        return None
    return integration in logs


def activity_context(name: str) -> dict:
    from base.views.activity import (
        run_status,  # late: that module imports the portal shell
    )

    all_runs = runs.list_recent_reconciler_runs(limit=RUNS_SHOWN)
    durations = _run_durations(all_runs)
    baseline = _baseline(all_runs, durations)
    entries = []
    for run, duration in list(zip(all_runs, durations))[:RUNS_CHECKED_FOR_MENTION]:
        status = run_status(run["outcome"], _run_state(run["outcome"], duration, baseline), duration, baseline)
        entries.append({
            "ts": run["startTime"], "operation": "Reconcile (all integrations)", "kind": "run",
            "status": status, "by": "", "run": run["name"], "mentions": run_mentions(run["name"], name),
        })
    audit_entries = [e for e in audit.read_audit() if audit_target_name(e.get("target", "")) == name][:AUDIT_ROWS_SHOWN]
    for e in audit_entries:
        entries.append({"ts": e.get("at", ""), "operation": e.get("action", ""), "kind": "audit", "status": None,
                        "by": e.get("who", ""), "run": "", "mentions": None})
    epoch = datetime.min.replace(tzinfo=UTC)
    entries.sort(key=lambda e: layout._parse_ts(e["ts"]) or epoch, reverse=True)
    for e in entries:
        e["time"] = when_text(e["ts"])
    return {"entries": entries, "runs_seen": len(all_runs[:RUNS_CHECKED_FOR_MENTION])}
