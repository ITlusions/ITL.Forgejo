from flask import Blueprint, request

from base.portal import show
from base.views import pipelines as views

bp = Blueprint("pipelines", __name__)


@bp.get("/manage/pipelines")
def pipelines():
    return show("pipelines", query=dict(request.args))


@bp.get("/manage/pipelines/repo")
def pipeline_repo():
    return views.repo_detail()


@bp.get("/manage/pipelines/source")
def pipeline_source():
    return views.source_detail()


@bp.post("/manage/pipelines/scan")
def pipelines_scan():
    return views.pipelines_scan()
