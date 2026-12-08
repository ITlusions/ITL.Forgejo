"""Identity pages: bindings list, cluster trust, access matrix, binding detail (Properties / Test & use / Activity),
plus the add and revoke POST handlers. Bindings come from the real CIIntegrations (base.services.identity)."""

import urllib.parse

from flask import Response, request

from base import layout
from base.config.settings import PUBLIC_BASE_URL
from base.portal import (
    current_groups,
    page,
    read_form,
    require_manager,
    require_trust_admin,
    respond,
    show,
)
from base.services import audit, ciintegrations, cluster_trust, kube
from base.services import identity as identity_service
from base.services.identity import UNAVAILABLE
from base.views.manage_common import render

# Importing the service registers the sidebar badge provider; named here to keep that import explicit.
SERVICES = (identity_service,)

VIEWS = (("bindings", "Bindings", "/manage/identity"), ("trust", "Cluster trust", "/manage/identity?view=trust"),
         ("matrix", "Access matrix", "/manage/identity?view=matrix"))
DETAIL_TABS = (("properties", "Properties"), ("test", "Test & use"), ("activity", "Activity"))
MODES = (("all", "Mode: All"), ("job", "Mode: Job"), ("pod", "Mode: Pod"))


def _common(bindings: list, error: str) -> dict:
    return {"views": VIEWS, "error": error, "total": len(bindings), "unavailable": UNAVAILABLE,
            "allowed_orgs": sorted(identity_service.ALLOWED_ORGS), "strategies": identity_service.STRATEGIES,
            "default_access": "write", "external_enabled": identity_service.external_enabled(),
            "external_issuers": identity_service.allowed_issuers(),
            "external_disabled_reason": identity_service.EXTERNAL_DISABLED_REASON}


@page("identity", "Identity")
def render_identity(identity: str, query: dict) -> str:
    bindings, error = identity_service.list_bindings()
    common = _common(bindings, error)
    name = (query.get("binding") or "").strip()
    if name:
        return _render_detail(bindings, name, query, common)
    view = query.get("view", "bindings")
    if view == "trust":
        trust = cluster_trust.assess(bindings, error, current_groups(), identity)
        return render("identity_trust.html", active="trust", issuers=identity_service.issuers_in_use(bindings),
                      preview=identity_service.authentication_configuration(bindings), bindings=bindings, trust=trust,
                      freshness_minutes=cluster_trust.FRESH_SECONDS // 60, **common)
    if view == "matrix":
        return render("identity_matrix.html", active="matrix", matrix=identity_service.access_matrix(bindings),
                      bindings=bindings, **common)
    mode = query.get("mode", "all") if query.get("mode") in ("all", "job", "pod") else "all"
    shown = identity_service.filter_bindings(bindings, mode)
    return render("identity.html", active="bindings", bindings=shown, mode=mode, modes=MODES,
                  wildcards=[b for b in bindings if b["wildcard"]], **common)


def _render_detail(bindings: list, name: str, query: dict, common: dict) -> str:
    binding = next((b for b in bindings if b["name"] == name), None)
    tab = query.get("tab", "properties") if query.get("tab") in ("properties", "test", "activity") else "properties"
    if binding is None:
        return render("identity_binding.html", binding=None, missing=name, tab=tab, tabs=DETAIL_TABS, active="bindings",
                      **common)
    context = {"conflicts": identity_service.repo_conflicts(binding) if tab == "properties" else []}
    if tab == "test":
        claims = identity_service.claims_from_query(binding, query)
        context = {"claims": claims, "ran": bool(query.get("run")),
                   "result": identity_service.evaluate(binding, claims) if query.get("run") else None,
                   "snippet": "" if binding["external"] else identity_service.workflow_snippet(binding),
                   "handover": identity_service.handover(binding) if binding["external"] else None}
        if binding["external"]:
            not_enforced = identity_service.PRESETS.get(binding["preset"], {}).get("not_enforced", ())
            context["not_enforced_claims"] = not_enforced
            context["claims_not_enforced"] = ", ".join(not_enforced) + " are NOT checked anywhere."
    elif tab == "activity":
        context = {"entries": identity_service.binding_audit(name)}
    return render("identity_binding.html", binding=binding, missing="", tab=tab, tabs=DETAIL_TABS, active="bindings",
                  integration_url=layout._account_url(binding["namespace"], binding["name"]),
                  integration_edit_url=layout._account_url(binding["namespace"], binding["name"], "edit"),
                  **common, **context)


def handle_add():
    who = require_manager()
    if isinstance(who, Response):
        return who
    form = read_form()
    values, error = identity_service.validate_new(form)
    if error:
        return show("identity", flash=f"{error} Nothing created.", query={})
    if form.get("preview") == "1" and values["strategy"] == identity_service.EXTERNAL:
        return show("identity", flash=(
            f"preview, nothing created: {values['name']!r} would put {values['name']}-bot in the Forgejo team "
            f"{values['org']}/{values['forgejo_team']} ({values['access']}), attached to the repository "
            f"{values['org']}/{values['repos'][0]} (it must exist on Forgejo)."), query={})
    try:
        flash = identity_service.create_binding(values, who)
    except Exception as e:  # noqa: BLE001 - admin page, must still render
        flash = f"failed to create {values['name']!r}: {e}"
    return show("identity", flash=flash, query={})


def handle_revoke():
    who = require_manager()
    if isinstance(who, Response):
        return who
    params = read_form()
    name = params.get("name", "").strip()
    binding = identity_service.get_binding(name) if name else None
    if binding is None:
        return show("identity", flash=f"{name!r} is not an identity binding - nothing done.", query={})
    if params.get("confirm", "").strip() != name:
        return show("identity", flash="the typed name did not match - nothing revoked.", query={"binding": name})
    try:
        ciintegrations.request_ci_deletion(binding["namespace"], name, who)
        audit.append_audit(who, "Requested deletion", f"{name} (identity binding)")
        flash = (f"revocation of {name!r} requested - the reconciler removes the bot from its Forgejo teams and "
                 "disables its login on its next run; the CIIntegration is deleted afterwards.")
    except Exception as e:  # noqa: BLE001 - admin page, must still render
        flash = f"failed to request revocation of {name!r}: {e}"
    return show("identity", flash=flash, query={})


# -- cluster trust: create and cancel a ClusterTrustRequest ------------------------------------------------------


TRUST_VIEW = {"view": "trust"}


def _cross_site() -> bool:
    """The existing POSTs carry no token: they rely on the SSO cookie plus a typed confirmation. These two also reject a
    browser-declared cross-site request (Sec-Fetch-Site, Origin), which a forged form from another site always sends."""
    site = request.headers.get("Sec-Fetch-Site", "")
    if site and site not in ("same-origin", "none"):
        return True
    origin = request.headers.get("Origin", "")
    if not origin:
        return False
    allowed = {request.host, urllib.parse.urlsplit(PUBLIC_BASE_URL).netloc} - {""}
    return urllib.parse.urlsplit(origin).netloc not in allowed


def _trust_refusal(who: str, code: str, flash: str) -> Response:
    audit.append_audit(who, "Refused cluster trust change", f"{code}; groups matched yes")
    return show("identity", flash=flash, query=TRUST_VIEW)


def handle_trust_apply():
    who = require_trust_admin()
    if isinstance(who, Response):
        return who
    if _cross_site():
        audit.append_audit(who, "Refused cluster trust change", "cross-site request; groups matched yes")
        return respond(403, "Refused: cross-site request.")
    params = read_form()
    bindings, error = identity_service.list_bindings()
    state = cluster_trust.assess(bindings, error, current_groups(), who)
    if not state["can_apply"]:
        return _trust_refusal(who, "blocked", f"Nothing requested: {state['block_reason']}")
    if params.get("confirm", "").strip() != state["confirm_text"]:
        return _trust_refusal(who, "confirmation mismatch", "the typed confirmation did not match - nothing requested.")
    if params.get("based_on", "") != state["observed"]["hash"] or params.get("desired", "") != state["desired_hash"]:
        return _trust_refusal(who, "stale form", "the live state or the bindings changed since you opened the dialog - "
                              "review the page and try again. Nothing requested.")
    try:
        name = cluster_trust.create_request(state["fields"], who, params.get("reason", ""), state["observed"]["hash"])
    except kube.KubeConflict:
        return _trust_refusal(who, "duplicate", "an identical request was created a moment ago - nothing more done.")
    except Exception as e:  # noqa: BLE001 - admin page, must still render
        return _trust_refusal(who, "create failed", f"failed to create the request: {e.__class__.__name__}.")
    audit.append_audit(who, "Requested cluster trust apply", f"{name}: groups matched yes")
    return show("identity", flash=f"request {name} created. The applier validates it on its next run; its mode decides "
                "whether anything is applied. Progress shows below.", query=TRUST_VIEW)


def handle_trust_cancel():
    who = require_trust_admin()
    if isinstance(who, Response):
        return who
    if _cross_site():
        audit.append_audit(who, "Refused cluster trust change", "cross-site request; groups matched yes")
        return respond(403, "Refused: cross-site request.")
    name = read_form().get("name", "").strip()
    try:
        problem = cluster_trust.cancel_request(name)
    except Exception as e:  # noqa: BLE001 - admin page, must still render
        problem = f"could not cancel: {e.__class__.__name__}."
    if problem:
        return _trust_refusal(who, "cancel refused", f"Nothing cancelled: {problem}")
    audit.append_audit(who, "Cancelled cluster trust request", f"{name}: groups matched yes")
    return show("identity", flash=f"cancellation of {name} requested; the applier marks it Cancelled on its next run.",
                query=TRUST_VIEW)
