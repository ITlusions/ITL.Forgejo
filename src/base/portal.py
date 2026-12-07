"""Request helpers shared by every view: responses, form parsing, the SSO and manager gate, and
the /manage page registry.

Views read like request handlers: ``respond``, ``read_form``, ``require_manager`` and ``show``. Views are plain synchronous functions; gunicorn runs them on threads, so blocking calls
to Kubernetes, GitHub and Forgejo are fine.

Typical /manage page::

    @page("activity", "Activity")
    def render_activity(identity: str, query: dict) -> str:
        return render_template("activity.html", ...)

    @manage_routes.get("/manage/activity")
    def activity():
        return show("activity", query=dict(request.args))
"""

import html
import urllib.parse
from collections.abc import Callable

from flask import Response, request

from base.config.settings import ALLOWED_ORGS
from base.layout import _app_page, _page
from base.services import audit, cluster_trust
from base.services.github import list_org_owners
from base.services.managers import manager_entry_matches, read_managers, write_managers

PAGES: dict[str, tuple[str, Callable]] = {}


def page(key: str, title: str):
    """Register a /manage page renderer: ``render(identity, query) -> body html``. The key
    matches ``base.layout._NAV``."""
    def register(fn: Callable) -> Callable:
        PAGES[key] = (title, fn)
        return fn
    return register


def respond(status: int, message: str, content_type: str = "text/plain") -> Response:
    return Response(message, status=status, mimetype=content_type)


def read_form() -> dict:
    """Last value wins for a repeated key, as the first version of the portal did."""
    raw = request.get_data(as_text=True)
    return {
        k: urllib.parse.unquote_plus(v)
        for k, v in (p.split("=", 1) for p in raw.split("&") if "=" in p)
    }


def read_form_multi(key: str) -> list:
    return urllib.parse.parse_qs(request.get_data(as_text=True)).get(key, [])


def current_identity() -> str:
    """Display form of who oauth2-proxy's forwardAuth vouches for: the email when present, else
    the Keycloak username. Empty when the request did not pass through the SSO gate."""
    email = (request.headers.get("X-Auth-Request-Email") or "").strip().lower()
    user = (request.headers.get("X-Auth-Request-User") or "").strip()
    return email or user


def current_identity_candidates() -> set:
    """Email and username, lowercased: a manager entry may be either form."""
    email = (request.headers.get("X-Auth-Request-Email") or "").strip().lower()
    user = (request.headers.get("X-Auth-Request-User") or "").strip().lower()
    return {c for c in (email, user) if c}


def display_name(identity: str) -> str:
    preferred = (request.headers.get("X-Auth-Request-Preferred-Username") or "").strip()
    return preferred or identity.split("@", 1)[0]


def require_manager():
    """Returns the caller's identity (str) when authorized, otherwise a ready Response. Callers do::

        who = require_manager()
        if isinstance(who, Response):
            return who
    """
    identity = current_identity()
    candidates = current_identity_candidates()
    if not identity:
        return respond(
            403,
            "No identity forwarded by the auth gateway - this endpoint must be reached "
            "through the SSO-gated Ingress (oauth2-proxy's forwardAuth), not directly.",
        )
    managers = read_managers()
    if not managers:
        # Bootstrap: nobody has been granted access yet. Seed every GitHub org owner across
        # ALLOWED_ORGS as a default manager, plus the current visitor so nobody is locked out.
        seeded = {identity}
        for org in sorted(ALLOWED_ORGS):
            seeded.update(login.lower() for login in list_org_owners(org))
        write_managers(sorted(seeded))
        return identity
    if any(manager_entry_matches(m, candidates) for m in managers):
        return identity
    managers_html = "".join(f"<li><code>{html.escape(m)}</code></li>" for m in managers)
    return respond(
        403,
        _page("Not authorized", f"""
<h1>Not authorized</h1>
<div class="card">
<p>Signed in as <code>{html.escape(identity)}</code>, but that's not on the manager list for
this receiver. Ask one of the current managers to add you from
<a href="/manage">/manage</a>:</p>
<ul class="docs-list">{managers_html}</ul>
</div>"""),
        content_type="text/html",
    )


def current_groups() -> frozenset:
    """Group names oauth2-proxy forwards in X-Auth-Request-Groups: comma separated, trimmed, one leading '/' dropped
    (Keycloak full-path style). Case is kept: comparison is exact. Empty when the header is absent. The raw header
    value is never logged or echoed."""
    groups = set()
    for part in (request.headers.get("X-Auth-Request-Groups") or "").split(","):
        part = part.strip()
        part = part.removeprefix("/")
        if part:
            groups.add(part)
    return frozenset(groups)


def require_trust_admin():
    """Manager AND member of CLUSTER_TRUST_REQUIRED_GROUP, with the feature enabled. Returns the identity or a ready
    403 Response; every refusal is audited with the reason code and the match result only, never the groups header.
    Fails closed on a disabled feature, an empty required group and a missing header."""
    who = require_manager()
    if isinstance(who, Response):
        if current_identity():
            audit.append_audit(current_identity(), "Refused cluster trust change", "not a manager; groups matched no")
        return who
    allowed, code = cluster_trust.gate(current_groups())
    if not allowed:
        audit.append_audit(who, "Refused cluster trust change", f"{code}; groups matched no")
        return respond(403, "Refused: " + cluster_trust.GATE_TEXT[code])
    return who


def show(page_key: str, flash: str = "", query: dict | None = None) -> Response:
    """Every /manage/* portal page goes through here: auth check, the page's own renderer, then
    the shared portal shell (top bar, sidebar, flash)."""
    identity = require_manager()
    if isinstance(identity, Response):
        return identity
    query = query or {}
    title, render = PAGES[page_key]
    body = render(identity, query)
    search = query.get("q", "") if page_key == "integrations" else ""
    return respond(200, _app_page(title, page_key, identity, body, flash=flash, search=search),
                   content_type="text/html")
