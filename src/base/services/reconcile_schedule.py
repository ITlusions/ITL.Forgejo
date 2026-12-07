"""The reconciler CronJob's schedule, for the Configuration page ("reconcileInterval").

Read-only and best effort: the portal's ServiceAccount may not be allowed to read CronJobs, in which case
the page says the value is unavailable instead of inventing one. Needs ``get`` and ``list`` on
``cronjobs.batch`` in the release namespace; the CronJob name carries the Helm release name, which the
portal does not know, so it is found by the same pod-template label the Activity page uses for the Jobs.
"""

import json
import re

from base.config.settings import CR_NAMESPACE
from base.services import kube

# Same label the Activity page's run lookup uses (services/runs.py); repeated so this module stands alone.
_RUN_LABEL_KEY = "app.kubernetes.io/name"
_RUN_LABEL_VALUE = "ci-integration-reconciler"

_EVERY_N_MINUTES = re.compile(r"^\*/(\d{1,2}) \* \* \* \*$")
_EVERY_N_HOURS = re.compile(r"^0 \*/(\d{1,2}) \* \* \*$")


def describe_schedule(cron: str) -> str:
    """A short reading of the common shapes ("every 5 minutes"); anything else is left to the cron text."""
    cron = " ".join((cron or "").split())
    match = _EVERY_N_MINUTES.match(cron)
    if match:
        n = int(match.group(1))
        return "every minute" if n == 1 else f"every {n} minutes"
    if cron == "* * * * *":
        return "every minute"
    match = _EVERY_N_HOURS.match(cron)
    if match:
        n = int(match.group(1))
        return "every hour" if n == 1 else f"every {n} hours"
    if cron == "0 * * * *":
        return "every hour"
    return ""


def read_reconcile_schedule():
    """``{"schedule": "*/5 * * * *", "name": ..., "suspended": bool, "reading": "every 5 minutes"}`` for the
    reconciler CronJob, or None when it cannot be read (no permission, not found, API error)."""
    try:
        batch = kube.get_kube()._batch
        listing = json.loads(batch.list_namespaced_cron_job(CR_NAMESPACE, _preload_content=False).data)
    except Exception:  # noqa: BLE001 - an unreadable schedule shows as unavailable
        return None
    for item in listing.get("items", []):
        spec = item.get("spec", {})
        labels = (((spec.get("jobTemplate") or {}).get("spec") or {}).get("template") or {}).get("metadata", {}).get("labels", {})
        if labels.get(_RUN_LABEL_KEY) != _RUN_LABEL_VALUE:
            continue
        cron = spec.get("schedule", "")
        if not cron:
            return None
        return {"schedule": cron, "name": item.get("metadata", {}).get("name", ""),
                "suspended": bool(spec.get("suspend")), "reading": describe_schedule(cron)}
    return None
