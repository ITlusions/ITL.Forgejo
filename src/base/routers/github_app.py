"""GitHub App: URL rules only; the handlers are in base.views.github_app."""

from flask import Blueprint, request

from base import portal
from base.views import github_app

# Importing the view registers its /manage page renderer; named here to keep that import explicit.
PAGE_ONLY_VIEWS = (github_app,)

bp = Blueprint("github_app", __name__)


@bp.get("/manage/github-app")
def github_app_page():
    return portal.show("github_app", query=request.args.to_dict())
