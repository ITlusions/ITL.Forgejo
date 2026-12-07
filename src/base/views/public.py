"""Unauthenticated endpoints: landing page, health probe, favicon, PWA files and the pre-login page.

None of these sit behind the manager gate on purpose: browsers fetch the icons and manifest
themselves, and the login page is what an unauthenticated visitor sees before signing in.
"""

import html
import json
from pathlib import Path

from flask import Response, render_template, request

from base import version as build_version
from base.config.settings import OWNER_ORG, PUBLIC_BASE_URL
from base.layout import PWA_FILES, PWA_MANIFEST, _doc, _page
from base.portal import respond
from base.services import credentials, metrics, nav_counts

IMAGE_DIR = Path(__file__).resolve().parents[2] / "assets" / "img"

# The log panel is an illustrative example, not live data: real CR names are repo names and
# some repos are private, so the landing page must never list them to an anonymous visitor.
_EXAMPLE_LOG = (
    ("12:04:11", "webhook", "", "repository.created {org}/ITL.Docs"),
    ("12:04:11", "receiver", "", "created ciintegration/itl-docs-ci"),
    ("12:05:00", "reconcile", "", "oidc authorized integration registered"),
    ("12:05:02", "reconcile", "", "team ci-write-itl-docs · write"),
    ("12:05:02", "ready", " ok", "itl-docs-ci"),
)


def healthz() -> Response:
    return respond(200, "ok")


def metrics_page() -> Response:
    """Prometheus scrape target. Like /version it is not routed by the public Ingress: Prometheus reaches it
    through the Service inside the cluster."""
    return Response(metrics.render(), status=200, content_type=metrics.CONTENT_TYPE)


def version() -> Response:
    """Which build is running. Not routed by the public Ingress, so it is for the cluster and kubectl
    port-forward only."""
    return respond(200, json.dumps(build_version.info()), content_type="application/json")


def not_found(_error=None) -> Response:
    return respond(404, "not found")


def _image(filename: str, content_type: str, max_age: int) -> Response:
    try:
        body = (IMAGE_DIR / filename).read_bytes()
    except FileNotFoundError:
        return not_found()
    response = Response(body, status=200, mimetype=content_type)
    response.headers["Cache-Control"] = f"public, max-age={max_age}"
    return response


def favicon() -> Response:
    return _image("favicon.png", "image/png", 86400)


def pwa_file(path: str) -> Response:
    """`path` is the request path (e.g. /pwa-icon-192.png), one of PWA_FILES."""
    if path not in PWA_FILES:
        return not_found()
    if path == "/manifest.webmanifest":
        response = Response(json.dumps(PWA_MANIFEST, indent=2), status=200,
                            mimetype="application/manifest+json")
        response.headers["Cache-Control"] = "public, max-age=3600"
        return response
    return _image(path.lstrip("/"), "image/png", 3600)


def _not_authorized_preview() -> Response:
    """What a signed-in visitor who is not on the manager list sees, shown without any account. Static on
    purpose: the real page names the visitor and lists the managers, which an anonymous preview must not."""
    body = render_template("public_not_authorized_preview.html")
    return respond(200, _page("Not authorized", body), content_type="text/html")


def login_redirect() -> Response:
    # The raw (still percent-encoded) rd value is forwarded untouched to oauth2-proxy, as before.
    query = request.query_string.decode()
    params = dict(p.split("=", 1) for p in query.split("&") if "=" in p)
    if params.get("preview") == "not-authorized":
        return _not_authorized_preview()
    target = f"{PUBLIC_BASE_URL}/oauth2/start?rd={params.get('rd', '')}"
    body = render_template(
        "public_login_redirect.html",
        target_attr=html.escape(target),
        # "</" is escaped so a crafted rd cannot close the script element.
        target_json=json.dumps(target).replace("</", "<\\/"),
    )
    return respond(200, _page("Signing you in", body), content_type="text/html")


def root() -> Response:
    example = [(t, k, cls, v.format(org=OWNER_ORG)) for t, k, cls, v in _EXAMPLE_LOG]
    body = render_template(
        "public_landing.html",
        org=OWNER_ORG,
        example=example,
        app_ok=credentials.github_app_configured(),
        # The fourth step is only claimed when runners really exist (the count is cached, None = unknown).
        runners_live=(nav_counts.count_for("runners") or 0) > 0,
    )
    return respond(200, _doc("Zero-touch CI onboarding", body, areas=("public",)), content_type="text/html")

