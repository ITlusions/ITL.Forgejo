"""Webhook deliveries: GitHub's delivery log for the App, and redelivering a failed one."""

from flask import Response, render_template

from base import portal
from base.config.settings import OWNER_ORG
from base.layout import _when
from base.portal import page, read_form, require_manager
from base.services import audit, credentials, github

# The receiver's "ignored: ..." response texts and how they read in the Result column.
IGNORED_REASONS = (
    ("ignored: fork", "fork"), ("ignored: archived", "archived"), ("ignored: event", "event not handled"),
    ("ignored: action", "action not handled"), ("ignored: owner", "org not allowed"),
)


def classify_delivery(d: dict) -> dict:
    """What the receiver did with one delivery: a result label (Onboarded, Ignored, Rejected, Failed or
    OK), its pill class, whether it can be redelivered, and a short reason read from the receiver's own
    response text (empty when the label says it all)."""
    code, text = d.get("status_code") or 0, d.get("response") or ""
    if code == 201 or text.startswith("created CIIntegration"):
        return {"label": "Onboarded", "cls": "pill-green", "failed": False, "reason": ""}
    if "already exists, skipping" in text:
        return {"label": "Ignored", "cls": "pill-neutral", "failed": False, "reason": "already onboarded"}
    for needle, reason in IGNORED_REASONS:
        if text.startswith(needle):
            return {"label": "Ignored", "cls": "pill-neutral", "failed": False, "reason": reason}
    if code == 401:
        return {"label": "Rejected", "cls": "pill-red", "failed": True, "reason": "invalid signature"}
    if code == 503:
        return {"label": "Rejected", "cls": "pill-red", "failed": True, "reason": "app not configured"}
    if 400 <= code < 500:
        return {"label": "Rejected", "cls": "pill-red", "failed": True, "reason": d.get("status") or f"HTTP {code}"}
    if code >= 500 or code == 0:
        return {"label": "Failed", "cls": "pill-red", "failed": True, "reason": d.get("status") or (f"HTTP {code}" if code else "no response")}
    return {"label": "OK", "cls": "pill-green", "failed": False, "reason": ""}

@page("webhooks", "Webhook deliveries")
def render_webhooks(identity: str, query: dict) -> str:
    deliveries = github.list_webhook_deliveries()
    slug = (credentials.read_credential("slug") or "").strip()
    rows = None
    if deliveries is not None:
        rows = []
        for d in deliveries:
            result = classify_delivery(d)
            rows.append({
                "delivered": _when(d.get("delivered_at", "")),
                "event": d.get("event", "") + (f".{d['action']}" if d.get("action") else ""),
                "redelivery": d.get("redelivery"),
                "subject": d.get("subject") or "—",
                "label": result["label"], "cls": result["cls"], "failed": result["failed"], "reason": result["reason"],
                "response": d.get("response") or "",
                "status_code": str(d.get("status_code") or "—"),
                "id": int(d["id"]) if result["failed"] else None,
            })
    return render_template("webhooks.html", rows=rows, slug=slug, owner_org=OWNER_ORG)


def webhook_redeliver():
    identity = require_manager()
    if isinstance(identity, Response):
        return identity
    delivery_id = read_form().get("id", "").strip()
    try:
        github.redeliver_webhook(delivery_id)
        audit.append_audit(identity, "Redelivered webhook", f"delivery {delivery_id}")
        flash = f"asked GitHub to redeliver delivery {delivery_id} - it shows up at the top of this list as a redelivery shortly."
    except Exception as e:  # noqa: BLE001 - admin page, must still render
        flash = f"redelivery of {delivery_id} failed: {e}"
    return portal.show("webhooks", flash=flash)
