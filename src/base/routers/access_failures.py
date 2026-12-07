"""Access failures: URL rules only; the handlers are in base.views.access_failures."""

from flask import Blueprint, request

from base import portal
from base.views import access_failures

# Importing the view registers its /manage page renderer; named here to keep that import explicit.
PAGE_ONLY_VIEWS = (access_failures,)

bp = Blueprint("access_failures", __name__)


@bp.get("/manage/access-failures")
def access_failures_page():
    return portal.show("access_failures", query=request.args.to_dict())
