"""Identity: URL rules only; the handlers are in base.views.identity."""

from flask import Blueprint, request

from base import portal
from base.views import identity

# Importing the view registers its /manage page renderer; named here to keep that import explicit.
PAGE_ONLY_VIEWS = (identity,)

bp = Blueprint("identity", __name__)


@bp.get("/manage/identity")
def identity_page():
    return portal.show("identity", query=request.args.to_dict())


@bp.post("/manage/identity/add")
def post_identity_add():
    return identity.handle_add()


@bp.post("/manage/identity/trust/apply")
def post_identity_trust_apply():
    return identity.handle_trust_apply()


@bp.post("/manage/identity/trust/cancel")
def post_identity_trust_cancel():
    return identity.handle_trust_cancel()


@bp.post("/manage/identity/revoke")
def post_identity_revoke():
    return identity.handle_revoke()
