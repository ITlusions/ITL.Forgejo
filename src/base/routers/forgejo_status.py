"""Forgejo: URL rules only; the handlers are in base.views.forgejo_status."""

from flask import Blueprint, request

from base import portal
from base.views import forgejo_status

# Importing the view registers its /manage page renderer; named here to keep that import explicit.
PAGE_ONLY_VIEWS = (forgejo_status,)

bp = Blueprint("forgejo_status", __name__)


@bp.get("/manage/forgejo")
def forgejo_status_page():
    return portal.show("forgejo", query=request.args.to_dict())
