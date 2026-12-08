"""GitHub App page: essentials with the real permissions, per-org installation table, JSON view, delete flow."""

import json

from flask import request

from base.config.settings import (
    ALLOWED_ORGS,
    CREDENTIALS_SECRET_NAME,
    DEFAULT_AUTH_STRATEGY,
    MANIFEST_NAME,
    PUBLIC_BASE_URL,
)
from base.portal import page
from base.services import github_app
from base.services.credentials import github_app_configured, read_credential
from base.views.manage_common import render


def _permission_warnings(report: dict) -> list:
    """Banners for the permissions panel, each with the exact permissions and what to do about them."""
    out = []
    for org in report["orgs"]:
        if org["missing"]:
            wanted = ", ".join(f"{k}: {v}" for k, v in sorted(org["missing"].items()))
            out.append({"tone": "warn", "title": f"Installation on {org['org']} has fewer permissions than the App requests",
                        "detail": f"Missing: {wanted}. Approve the pending permission change on GitHub as an organization owner.",
                        "href": org["settings_url"], "label": "Review on GitHub"})
    expected = report.get("expected") or {}
    for name, level in sorted(report["beyond"].items()):
        risky = level in ("write", "admin")
        if name in expected:
            # Expected at a lower level (for example read) but the App or an installation holds more.
            out.append({"tone": "bad" if risky else "warn",
                        "title": f"Permission higher than expected: {name}: {level} (expected: {expected[name]})",
                        "detail": f"The manifest only asks for {name}: {expected[name]}. Lower it to {expected[name]} in the App "
                                  "settings on GitHub, and update the installation if it follows.",
                        "href": "", "label": ""})
            continue
        out.append({"tone": "bad" if risky else "warn",
                    "title": f"Permission beyond what the portal uses: {name}: {level}",
                    "detail": ("This is a write-level permission that the manifest does not ask for; remove it in the App settings on GitHub."
                               if risky else "The portal does not need this. Consider removing it in the App settings on GitHub."),
                    "href": "", "label": ""})
    return out


@page("github_app", "GitHub App")
def render_github_app(identity: str, query: dict) -> str:
    if not github_app_configured():
        return render("github_app.html", configured=False)
    if query.get("refresh") == "1":
        github_app.refresh()
    orgs = sorted(ALLOWED_ORGS)
    report = github_app.permission_report(orgs)
    app = report["app"] or {}
    slug = app.get("slug") or (read_credential("slug") or "").strip()
    app_id = app.get("id") if app.get("id") is not None else (read_credential("app_id") or "").strip()

    # Checked orgs from the "Install on checked orgs" form: only allowed orgs, only ones not installed.
    picked = [o for o in request.args.getlist("install") if o in ALLOWED_ORGS]
    rows = []
    for entry in report["orgs"]:
        row = {"org": entry["org"], "state": entry["state"], "error": entry["error"], "href": "", "granted": entry["granted"]}
        if entry["state"] is False:
            row["href"] = github_app.install_href(entry["org"])
        rows.append(row)
    install_links = [{"org": r["org"], "href": r["href"]} for r in rows if r["org"] in picked and r["href"]]

    json_text = json.dumps(github_app.app_json(report, orgs), indent=2)
    requested = report["requested"]
    return render(
        "github_app.html", configured=True, slug=slug, app_id=app_id, name=app.get("name") or MANIFEST_NAME,
        owner=app.get("owner", ""), webhook=f"{PUBLIC_BASE_URL}{github_app.WEBHOOK_PATH}",
        events=", ".join(app.get("events") or github_app.expected_events()),
        events_real=bool(app.get("events")),
        permissions=github_app.format_permissions(requested) if requested is not None else "",
        permissions_known=requested is not None, read_error=report["error"],
        expected=github_app.format_permissions(report["expected"]),
        warnings=_permission_warnings(report), rows=rows, install_links=install_links,
        json_text=json_text, default_auth=DEFAULT_AUTH_STRATEGY, secret_name=CREDENTIALS_SECRET_NAME,
        confirm_text=slug or MANIFEST_NAME,
    )
