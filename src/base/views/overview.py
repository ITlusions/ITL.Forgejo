"""The /manage/overview page: the GitHub App as a resource, with Monitoring / Properties / Needs attention / Get started tabs.

Everything shown is read from the real sources: the stored credentials, the CIIntegrations, the reconciler runs and
GitHub's own record of the App (GET /app for the granted permissions and events, the newest webhook delivery for the
"receiving" state). The GitHub reads are cached for a minute and tolerate failure: an unreadable value is shown as
unreadable, never replaced by what the manifest merely asked for.
"""

import json
import threading
import time

from base import layout
from base.config.settings import (
    ALLOWED_ORGS,
    CR_NAMESPACE,
    CREDENTIALS_SECRET_NAME,
    DEFAULT_AUTH_STRATEGY,
    MANIFEST_NAME,
    OWNER_ORG,
    PUBLIC_BASE_URL,
)
from base.portal import page
from base.services import ciintegrations, credentials, github, managers
from base.views import dashboard
from base.views.manage_common import render

TABS = ("monitoring", "properties", "attention", "started")
FACTS_TTL_SECONDS = 60
ATTENTION_PREVIEW = 3
HTTP_REDIRECT_MIN = 300  # a delivery status below this counts as received

_facts_lock = threading.Lock()
_facts_cache: dict = {"at": 0.0, "value": None}


def reset_app_facts() -> None:
    """Drop the cached GitHub reads (tests)."""
    with _facts_lock:
        _facts_cache.update(at=0.0, value=None)


def _read_app_facts() -> dict:
    """What GitHub itself says about the App. Keys: ``ok`` (the App record was read), ``permissions`` (dict),
    ``events`` (list), ``owner`` (login), ``delivery`` (the newest webhook delivery or None)."""
    facts = {"ok": False, "permissions": {}, "events": [], "owner": "", "delivery": None}
    try:
        jwt = github.app_jwt()
        record = github._github_app_request("GET", "/app", jwt) or {}
    except Exception:  # noqa: BLE001 - status display only; the page says "could not read"
        return facts
    facts.update(ok=True, permissions=dict(record.get("permissions") or {}), events=list(record.get("events") or []),
                 owner=((record.get("owner") or {}).get("login") or ""))
    try:
        latest = github._github_app_request("GET", "/app/hook/deliveries?per_page=1", jwt) or []
        facts["delivery"] = latest[0] if latest else None
    except Exception:  # noqa: BLE001 - the receiving state becomes "unknown"
        facts["delivery"] = False
    return facts


def app_facts() -> dict:
    """``_read_app_facts`` behind a short cache so a refresh storm costs one GitHub round trip per minute."""
    now = time.monotonic()
    with _facts_lock:
        if _facts_cache["value"] is not None and now - _facts_cache["at"] < FACTS_TTL_SECONDS:
            return _facts_cache["value"]
        value = _read_app_facts()
        # A failed read is cached too (for the same minute), so an unreachable GitHub does not make every page slow.
        _facts_cache.update(at=now, value=value)
        return value


def _webhook_state(configured: bool, facts: dict) -> tuple:
    """(label, pill tone, detail) for the webhook line of Essentials."""
    if not configured:
        return "Not configured", "amber", ""
    delivery = facts.get("delivery")
    if not facts.get("ok") or delivery is False:
        return "Unknown", "neutral", "GitHub's delivery log could not be read"
    if not delivery:
        return "No deliveries yet", "neutral", ""
    code = delivery.get("status_code") or 0
    when = layout._ago(delivery.get("delivered_at", ""))
    if 0 < code < HTTP_REDIRECT_MIN:
        return "Receiving", "green", f"last delivery {when}"
    return "Last delivery failed", "red", f"HTTP {code or 'no response'}, {when}"


def _json_view(slug: str, app_id: str, owner: str, facts: dict, orgs: list) -> str:
    """The non-secret App record shown in the JSON view dialog. No credential value is ever included."""
    return json.dumps({
        "slug": slug, "id": app_id, "owner": owner,
        "webhook_url": f"{PUBLIC_BASE_URL}/github-webhook",
        "events": facts["events"] if facts.get("ok") else None,
        "permissions": facts["permissions"] if facts.get("ok") else None,
        "allowed_orgs": orgs,
    }, indent=2)


def _get_started(configured: bool, org_rows: list, total: int) -> list:
    """Setup progress, each step from real state: (state, title, detail, href, action)."""
    missing = [r["org"] for r in org_rows if r["installed"] is False]
    unknown = [r["org"] for r in org_rows if r["installed"] is None]
    if not configured:
        install = ("none", "Install the App on your orgs", "Available once the App is configured.", "", "")
    elif missing:
        install = ("bad", "Install the App on your orgs", "Not installed on: " + ", ".join(missing), "", "")
    elif unknown:
        install = ("warn", "Install the App on your orgs", "Could not confirm: " + ", ".join(unknown), "", "")
    else:
        install = ("ok", "Install the App on your orgs", "Installed on every allowed org.", "", "")
    return [
        ("ok" if configured else "bad", "Configure the GitHub App",
         "Credentials are stored." if configured else "No credentials stored yet.",
         "" if configured else "/setup", "" if configured else "Run setup"),
        install,
        ("ok" if total else "wait", "Create or onboard a repository",
         f"{total} integration{'s exist' if total != 1 else ' exists'}." if total else "A new repository in an allowed org is onboarded automatically.",
         "/manage/reprovision", "Re-provision repos"),
    ]


@page("overview", "Overview")
def render_overview(identity: str, query: dict) -> str:
    configured = credentials.github_app_configured()
    cis = ciintegrations.list_ciintegrations()
    manager_list = managers.read_managers() or []
    slug = (credentials.read_credential("slug") or "").strip() if configured else ""
    app_id = (credentials.read_credential("app_id") or "").strip() if configured else ""
    ready = sum(1 for ci in cis if ci["phase"] == "Ready")
    failed = sum(1 for ci in cis if ci["phase"] == "Failed")
    tab = query.get("tab", "") if query.get("tab", "") in TABS else "monitoring"

    orgs = sorted(ALLOWED_ORGS)
    org_rows, missing = [], []
    for org in orgs:
        state = layout.app_installed_on(org)
        if state is False:
            missing.append(org)
        org_rows.append({"org": org, "installed": state})
    install_buttons = []
    if missing:
        org_ids = github.resolve_org_ids(missing)
        install_buttons = [{"org": org, "href": github.install_url_for_org(org, org_ids)} for org in missing]

    facts = app_facts() if configured else {"ok": False, "permissions": {}, "events": [], "owner": "", "delivery": None}
    attention = layout._attention_items(cis)
    last = max((ci["lastReconcileTime"] for ci in cis if layout._parse_ts(ci["lastReconcileTime"])),
               key=lambda ts: layout._parse_ts(ts), default="")
    webhook_label, webhook_tone, webhook_detail = _webhook_state(configured, facts)
    owner = facts["owner"] or OWNER_ORG

    context = {
        "tab": tab,
        "configured": configured,
        "slug": slug,
        "app_id": app_id,
        "manifest_name": MANIFEST_NAME,
        "owner": owner,
        "orgs": orgs,
        "cr_namespace": CR_NAMESPACE,
        "default_auth_strategy": DEFAULT_AUTH_STRATEGY,
        "manager_count": len(manager_list),
        "integration_summary": f"{len(cis)} ({ready} ready)",
        "public_base_url": PUBLIC_BASE_URL,
        "credentials_secret_name": CREDENTIALS_SECRET_NAME,
        "org_rows": org_rows,
        "install_buttons": install_buttons,
        "attention": attention,
        "attention_preview": ATTENTION_PREVIEW,
        "total": len(cis),
        "ready_count": ready,
        "failed_count": failed,
        "last_reconcile_short": layout._ago(last, short=True),
        "webhook_label": webhook_label,
        "webhook_tone": webhook_tone,
        "webhook_detail": webhook_detail,
        "last_reconcile_text": layout._ago(last),
        "facts": facts,
        "permissions": sorted(facts["permissions"].items()),
        "events": facts["events"],
        "json_view": _json_view(slug, app_id, owner, facts, orgs) if configured else "",
        "get_started": _get_started(configured, org_rows, len(cis)),
    }
    if tab == "monitoring":
        context.update(dashboard.run_chart_context())
    return render("overview_page.html", **context)
