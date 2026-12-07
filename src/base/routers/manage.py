from flask import Blueprint, request

from base.portal import respond, show
from base.views import accounts, dashboard, integrations, overview, reprovision
from base.views.manage_common import query_params

# Importing the page modules registers their renderers with base.portal.PAGES.
PAGE_MODULES = (dashboard, integrations, overview)

bp = Blueprint("manage", __name__)


@bp.get("/manage")
def manage_dashboard():
    return show("dashboard", query=query_params())


@bp.get("/manage/overview")
def manage_overview():
    return show("overview", query=query_params())


@bp.get("/manage/integrations")
def manage_integrations():
    return show("integrations", query=query_params())


@bp.get("/manage/reprovision")
def manage_reprovision():
    return show("reprovision", query=query_params())


@bp.post("/manage/reprovision")
def post_reprovision():
    return reprovision.handle_reprovision()


@bp.get("/manage/accounts")
def manage_account():
    # Only "/manage/accounts?..." is a page; the bare path is a plain 404.
    if not request.query_string:
        return respond(404, "not found")
    return accounts.account_detail()


@bp.post("/manage/accounts/edit")
def post_account_edit():
    return accounts.handle_account_edit()


@bp.post("/manage/accounts/add-repo")
def post_account_add_repo():
    return accounts.handle_account_add_repo()


@bp.post("/manage/accounts/delete")
def post_account_delete():
    return accounts.handle_account_delete()


@bp.post("/manage/accounts/grant-access")
def post_account_grant_access():
    return accounts.handle_account_grant_access()


@bp.get("/manage/integrations/reprovision-repos")
def manage_integrations_reprovision_repos():
    return integrations.reprovision_repos()


@bp.post("/manage/accounts/delete-many")
def post_accounts_delete_many():
    return accounts.handle_accounts_delete_many()


@bp.post("/manage/accounts/remove-access")
def post_account_remove_access():
    return accounts.handle_account_remove_access()