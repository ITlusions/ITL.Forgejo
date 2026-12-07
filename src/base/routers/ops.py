"""Operations pages: activity, webhooks, audit, managers, configuration and the data feeds."""

from flask import Blueprint, request

from base import portal
from base.views import activity, audit, configuration, feeds, managers, webhooks

bp = Blueprint("ops", __name__)

# Importing the view modules registers their /manage page renderers; configuration has no
# route handler of their own, so name it here to keep that import explicit.
PAGE_ONLY_VIEWS = (configuration,)


@bp.get("/manage/activity")
def activity_page():
    return portal.show("activity", query=request.args.to_dict())


@bp.get("/manage/activity/run")
def activity_run():
    return activity.activity_run()


@bp.get("/manage/activity.csv")
def activity_csv():
    return activity.activity_csv()


@bp.post("/manage/activity/delete")
def activity_delete():
    return activity.activity_delete(clear_all=False)


@bp.post("/manage/activity/clear")
def activity_clear():
    return activity.activity_delete(clear_all=True)


@bp.get("/manage/webhooks")
def webhooks_page():
    return portal.show("webhooks", query=request.args.to_dict())


@bp.post("/manage/webhooks/redeliver")
def webhooks_redeliver():
    return webhooks.webhook_redeliver()


@bp.get("/manage/audit")
def audit_page():
    return portal.show("audit")


@bp.get("/manage/managers")
def managers_page():
    return portal.show("managers")


@bp.post("/manage/managers/add")
def managers_add():
    return managers.manager_add()


@bp.post("/manage/managers/sync-owners")
def managers_sync_owners():
    return managers.manager_sync_owners()


@bp.post("/manage/managers/remove")
def managers_remove():
    return managers.manager_remove()


@bp.get("/manage/configuration")
def configuration_page():
    return portal.show("configuration")


@bp.get("/manage/search.json")
def search_json():
    return feeds.data_feed("/manage/search.json")


@bp.get("/manage/notifications.json")
def notifications_json():
    return feeds.data_feed("/manage/notifications.json")


@bp.get("/manage/directory.json")
def directory_json():
    return feeds.data_feed("/manage/directory.json")


@bp.get("/manage/audit.csv")
def audit_csv():
    return audit.audit_csv()
