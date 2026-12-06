"""The /manage/overview page: App configuration, per-org installation state and key settings."""

from base import layout
from base.config.settings import (
    ALLOWED_ORGS,
    CR_NAMESPACE,
    CREDENTIALS_SECRET_NAME,
    DEFAULT_AUTH_STRATEGY,
    MANIFEST_NAME,
    PUBLIC_BASE_URL,
)
from base.portal import page
from base.services import ciintegrations, credentials, github, managers
from base.views.manage_common import render


@page("overview", "Overview")
def render_overview(identity: str, query: dict) -> str:
    configured = credentials.github_app_configured()
    cis = ciintegrations.list_ciintegrations()
    manager_list = managers.read_managers() or []
    slug = (credentials.read_credential("slug") or "").strip() if configured else ""
    app_id = (credentials.read_credential("app_id") or "").strip() if configured else ""
    ready = sum(1 for ci in cis if ci["phase"] == "Ready")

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

    return render(
        "overview_page.html",
        configured=configured,
        slug=slug,
        app_id=app_id,
        manifest_name=MANIFEST_NAME,
        orgs=orgs,
        cr_namespace=CR_NAMESPACE,
        default_auth_strategy=DEFAULT_AUTH_STRATEGY,
        manager_count=len(manager_list),
        integration_summary=f"{len(cis)} ({ready} ready)",
        public_base_url=PUBLIC_BASE_URL,
        credentials_secret_name=CREDENTIALS_SECRET_NAME,
        org_rows=org_rows,
        install_buttons=install_buttons,
    )
