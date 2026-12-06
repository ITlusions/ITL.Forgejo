from flask import Blueprint, request

from base.portal import show
from base.views import packages as views

bp = Blueprint("packages", __name__)


@bp.get("/manage/packages")
def packages():
    return show("packages", query=dict(request.args))


@bp.get("/manage/packages/detail")
def package_detail():
    return views.package_detail()


@bp.post("/manage/packages/scan")
def packages_scan():
    return views.packages_scan()
