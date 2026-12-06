"""Configuration page: the deployment defaults, read-only."""

from flask import render_template

from base.config.settings import (
    ALLOWED_ORGS,
    DEFAULT_AUTH_STRATEGY,
    DEFAULT_SCOPE,
    DEFAULT_TEAM_NAME,
    SKIP_ARCHIVED,
    SKIP_FORKS,
)
from base.portal import page


@page("configuration", "Configuration")
def render_configuration(identity: str, query: dict) -> str:
    return render_template(
        "configuration.html",
        orgs=", ".join(sorted(ALLOWED_ORGS)) or "—",
        auth_strategy=DEFAULT_AUTH_STRATEGY, team_name=DEFAULT_TEAM_NAME, scope=DEFAULT_SCOPE,
        skip_forks=str(SKIP_FORKS).lower(), skip_archived=str(SKIP_ARCHIVED).lower(),
    )
