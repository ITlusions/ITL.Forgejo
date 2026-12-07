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
from base.services import reconcile_schedule

# Everything except the schedule reaches the portal as environment variables that the chart fills from
# values.yaml (ciWebhookReceiver.*), so "values.yaml" is the honest source; the schedule is read live.
VALUES_SOURCE = "values.yaml"
SCHEDULE_SOURCE = "CronJob (ciIntegrationController.schedule)"


def settings_rows() -> list:
    """(name, value, source, note) per setting, in display order. skipForks and skipArchived are separate rows."""
    schedule = reconcile_schedule.read_reconcile_schedule()
    if schedule is None:
        interval = ("unavailable", "The reconciler CronJob could not be read (the portal may lack permission to list CronJobs).")
    else:
        interval = (schedule["schedule"], " - ".join(part for part in (
            schedule["reading"], "suspended" if schedule["suspended"] else "") if part))
    return [
        ("allowedOrgs", ", ".join(sorted(ALLOWED_ORGS)) or "—", VALUES_SOURCE, ""),
        ("defaultAuthStrategy", DEFAULT_AUTH_STRATEGY, VALUES_SOURCE, ""),
        ("defaultTeamName", DEFAULT_TEAM_NAME, VALUES_SOURCE, ""),
        ("defaultScope", DEFAULT_SCOPE, VALUES_SOURCE, ""),
        ("skipForks", str(SKIP_FORKS).lower(), VALUES_SOURCE, ""),
        ("skipArchived", str(SKIP_ARCHIVED).lower(), VALUES_SOURCE, ""),
        ("reconcileInterval", interval[0], SCHEDULE_SOURCE, interval[1]),
    ]


@page("configuration", "Configuration")
def render_configuration(identity: str, query: dict) -> str:
    return render_template("configuration.html", settings=settings_rows())
