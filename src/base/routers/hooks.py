from flask import Blueprint

from base.views import hooks

bp = Blueprint("hooks", __name__)

bp.add_url_rule("/github-webhook", view_func=hooks.github_webhook, methods=["POST"])
