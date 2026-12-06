from flask import Blueprint

from base.views import setup

bp = Blueprint("setup", __name__)

bp.add_url_rule("/setup", view_func=setup.setup)
bp.add_url_rule("/setup/import", view_func=setup.setup_import, methods=["POST"])
bp.add_url_rule("/github-app-callback", view_func=setup.callback)
bp.add_url_rule("/manage/app/remove", view_func=setup.app_remove, methods=["POST"])
