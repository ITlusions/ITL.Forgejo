"""Webhook deliveries: GitHub's delivery log for the App, and redelivering a failed one."""

from flask import Response, render_template

from base import portal
from base.config.settings import OWNER_ORG
from base.layout import _when
from base.portal import page, read_form, require_manager
from base.services import audit, credentials, github


def delivery_result(d: dict):
    """Maps a delivery's HTTP status and the receiver's own response text to
    (label, pill class, failed)."""
    code, text = d.get("status_code") or 0, d.get("response") or ""
    if code == 201 or text.startswith("created CIIntegration"):
        return "Created CR", "pill-green", False
    if "already exists, skipping" in text:
        return "Already onboarded", "pill-neutral", False
    for needle, label in (("ignored: fork", "Skipped: fork"), ("ignored: archived", "Skipped: archived"),
                          ("ignored: event", "Ignored event"), ("ignored: action", "Ignored action"),
                          ("ignored: owner", "Org not allowed")):
        if text.startswith(needle):
            return label, "pill-neutral", False
    if code == 401:
        return "Invalid signature", "pill-red", True
    if code == 503:
        return "App not configured", "pill-red", True
    if code >= 400 or code == 0:
        return f"Failed ({d.get('status') or code})", "pill-red", True
    return "OK", "pill-green", False


@page("webhooks", "Webhook deliveries")
def render_webhooks(identity: str, query: dict) -> str:
    deliveries = github.list_webhook_deliveries()
    slug = (credentials.read_credential("slug") or "").strip()
    rows = None
    if deliveries is not None:
        rows = []
        for d in deliveries:
            label, cls, failed = delivery_result(d)
            rows.append({
                "delivered": _when(d.get("delivered_at", "")),
                "event": d.get("event", "") + (f".{d['action']}" if d.get("action") else ""),
                "redelivery": d.get("redelivery"),
                "subject": d.get("subject") or "—",
                "label": label, "cls": cls, "failed": failed,
                "response": d.get("response") or "",
                "status_code": str(d.get("status_code") or "—"),
                "id": int(d["id"]) if failed else None,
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
