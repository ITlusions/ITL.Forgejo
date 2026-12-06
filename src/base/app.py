"""Flask application factory.

Blueprints live in ``base/routers`` (URL rules only), their handlers in ``base/views``, and the
integrations (Kubernetes, GitHub, Forgejo) in ``base/services``. Page bodies are Jinja templates
in ``templates/``.
"""

import logging
from importlib import import_module

from flask import Flask

from base.config import settings

BLUEPRINT_MODULES = (
    "base.routers.public",    # /, /healthz, favicon, PWA files, /login-redirect
    "base.routers.hooks",     # POST /github-webhook
    "base.routers.setup",     # /setup, /setup/import, /github-app-callback, /manage/app/remove
    "base.routers.manage",    # dashboard, overview, integrations, reprovision, accounts
    "base.routers.ops",       # activity, webhooks, audit, managers, configuration, data feeds
    "base.routers.packages",  # packages, package detail, scan
)


def create_app(validate: bool = True) -> Flask:
    if validate:
        settings.validate()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    app = Flask(__name__, template_folder="../templates", static_folder=None)
    for name in BLUEPRINT_MODULES:
        app.register_blueprint(import_module(name).bp)
    return app
