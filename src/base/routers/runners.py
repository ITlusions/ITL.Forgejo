"""Runners: URL rules only; the handlers are in base.views.runners."""

from flask import Blueprint, request

from base import portal
from base.views import runners

# Importing the view registers its /manage page renderer; named here to keep that import explicit.
PAGE_ONLY_VIEWS = (runners,)

bp = Blueprint("runners", __name__)


@bp.get("/manage/runners")
def runners_page():
    return portal.show("runners", query=request.args.to_dict())


@bp.get("/manage/runners/new")
def runners_new():
    return portal.show("runners", query={**request.args.to_dict(), "view": "new"})


@bp.get("/manage/runners/detail")
def runners_detail():
    return portal.show("runners", query={**request.args.to_dict(), "view": "detail"})


@bp.post("/manage/runners/scale")
def runners_scale():
    return runners.runners_scale()


@bp.post("/manage/runners/restart")
def runners_restart():
    return runners.runners_restart()
