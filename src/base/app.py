"""Flask application factory.

Blueprints live in ``base/routers`` (URL rules only), their handlers in ``base/views``, and the
integrations (Kubernetes, GitHub, Forgejo) in ``base/services``. Page bodies are Jinja templates
in ``templates/``.
"""

import logging
import time
from importlib import import_module

from flask import Flask, g, request

from base.config import settings
from base.services import metrics

BLUEPRINT_MODULES = (
    "base.routers.public",    # /, /healthz, /metrics, favicon, PWA files, /login-redirect
    "base.routers.hooks",     # POST /github-webhook
    "base.routers.setup",     # /setup, /setup/import, /github-app-callback, /manage/app/remove
    "base.routers.manage",    # dashboard, overview, integrations, reprovision, accounts
    "base.routers.ops",       # activity, webhooks, audit, managers, configuration, data feeds
    "base.routers.packages",  # packages, package detail, scan
    "base.routers.pipelines",  # pipelines, repo and source detail, scan
    "base.routers.diagnose",  # /manage/diagnose
    "base.routers.runners",  # /manage/runners
    "base.routers.identity",  # /manage/identity
    "base.routers.github_app",  # /manage/github-app
    "base.routers.forgejo_status",  # /manage/forgejo
    "base.routers.access_failures",  # /manage/access-failures
)


def create_app(validate: bool = True) -> Flask:
    if validate:
        settings.validate()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    app = Flask(__name__, template_folder="../templates", static_folder=None)
    for name in BLUEPRINT_MODULES:
        app.register_blueprint(import_module(name).bp)

    @app.before_request
    def _start_timer():
        g.request_started = time.perf_counter()

    @app.after_request
    def _count_request(response):
        # The URL rule, not the raw path: unknown URLs all land in "unmatched", so scanners cannot create series.
        rule = request.url_rule.rule if request.url_rule else "unmatched"
        metrics.observe_request(request.method, rule, response.status_code, time.perf_counter() - g.get("request_started", time.perf_counter()))
        return response

    return app
