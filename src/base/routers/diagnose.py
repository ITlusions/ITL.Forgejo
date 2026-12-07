"""Diagnose and solve problems: URL rules only; the handlers are in base.views.diagnose."""

from flask import Blueprint, request

from base import portal
from base.views import diagnose

# Importing the view registers its /manage page renderer; named here to keep that import explicit.
PAGE_ONLY_VIEWS = (diagnose,)

bp = Blueprint("diagnose", __name__)


@bp.get("/manage/diagnose")
def diagnose_page():
    return portal.show("diagnose", query=request.args.to_dict())
