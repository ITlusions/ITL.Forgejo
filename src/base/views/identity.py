"""Identity pages: bindings list, cluster trust, access matrix, binding detail (Properties / Test & use / Activity),
plus the add and revoke POST handlers. Bindings come from the real CIIntegrations (base.services.identity)."""

from flask import Response

from base import layout
from base.portal import page, read_form, require_manager, show
from base.services import audit, ciintegrations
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
            "default_access": "write"}


@page("identity", "Identity")
def render_identity(identity: str, query: dict) -> str:
    bindings, error = identity_service.list_bindings()
    common = _common(bindings, error)
    name = (query.get("binding") or "").strip()
    if name:
        return _render_detail(bindings, name, query, common)
    view = query.get("view", "bindings")
    if view == "trust":
        return render("identity_trust.html", active="trust", issuers=identity_service.issuers_in_use(bindings),
                      preview=identity_service.authentication_configuration(bindings), bindings=bindings, **common)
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
    context = {}
    if tab == "test":
        claims = identity_service.claims_from_query(binding, query)
        context = {"claims": claims, "ran": bool(query.get("run")),
                   "result": identity_service.evaluate(binding, claims) if query.get("run") else None,
                   "snippet": identity_service.workflow_snippet(binding)}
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
    values, error = identity_service.validate_new(read_form())
    if error:
        return show("identity", flash=f"{error} Nothing created.", query={})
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
