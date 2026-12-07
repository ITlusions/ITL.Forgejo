"""Reconciler Job runs shown on the Activity page.

access goes through the Kubernetes client.
"""

import re
from datetime import UTC, datetime, timedelta

from base.config.settings import CR_NAMESPACE
from base.services import kube

_RUN_LABEL_KEY = "app.kubernetes.io/name"
_RUN_LABEL_VALUE = "ci-integration-reconciler"
_RUN_LABEL = f"{_RUN_LABEL_KEY}={_RUN_LABEL_VALUE}"


def _job_outcome(status: dict) -> str:
    if status.get("succeeded"):
        return "succeeded"
    if status.get("failed"):
        return "failed"
    return "running"


def list_recent_reconciler_runs(limit: int = 10) -> list:
    """Recent runs of the existing ci-integration-reconciler CronJob, not an invented
    in-memory event log in this process - a ring buffer here would only ever reflect one pod's
    uptime (lost on every restart/rollout) and wouldn't show anything the reconciler itself
    did on its own schedule, which is most of what actually provisions a CR after this
    receiver applies it. Label confirmed live: app.kubernetes.io/name=ci-integration-
    reconciler (set by the CronJob's own pod template, same across every Job it spawns)."""
    k = kube.get_kube()
    try:
        items = k.list_jobs(CR_NAMESPACE, _RUN_LABEL)  # oldest first
    except Exception:  # noqa: BLE001 - dashboard, an unreadable list shows as empty
        return []
    # Why a run failed, for the Activity list: one pod query for all runs, newest pod per Job.
    reasons = {}
    try:
        for pod in k.list_pods(CR_NAMESPACE, _RUN_LABEL):
            job = pod.get("metadata", {}).get("labels", {}).get("job-name", "")
            for cs in pod.get("status", {}).get("containerStatuses", []):
                term = (cs.get("state") or {}).get("terminated")
                if term and term.get("exitCode"):
                    reasons[job] = f"exit {term.get('exitCode')}" + (f" · {term['reason']}" if term.get("reason") else "")
    except Exception:  # noqa: BLE001, S110 - reasons are optional decoration
        pass
    out = []
    for item in items[-limit:]:
        status = item.get("status", {})
        outcome = _job_outcome(status)
        name = item.get("metadata", {}).get("name", "")
        out.append({
            "name": name,
            "startTime": status.get("startTime", ""),
            "completionTime": status.get("completionTime", ""),
            "outcome": outcome,
            "reason": reasons.get(name, "") if outcome == "failed" else "",
        })
    out.reverse()  # most recent first
    return out


RUNS_SCAN_LIMIT = 500  # upper bound on Jobs read for a time window; the CronJob history limit is far lower


def list_reconciler_runs_since(hours: float, now: datetime | None = None) -> list:
    """Reconciler runs that started within the last ``hours`` hours, most recent first (same shape as
    ``list_recent_reconciler_runs``). A time window instead of "the last N Jobs": the dashboard chart says
    "last 24 h", so it must not show a run from last week just because few runs happened since.

    Only Jobs still present are listed: the CronJob's history limit decides how many finished Jobs the
    cluster keeps, so a long window can show fewer runs than really happened. A Job that has no startTime
    yet (never scheduled, or failed before it started) cannot be placed in time, so it is kept rather than
    hidden, because a failure that vanishes from the chart is worse than one drawn as a stub.
    ``now`` is injectable for tests."""
    now = now or datetime.now(UTC)
    cutoff = now - timedelta(hours=hours)
    out = []
    for run in list_recent_reconciler_runs(limit=RUNS_SCAN_LIMIT):
        start = _parse_time(run.get("startTime", ""))
        if start is None or start >= cutoff:
            out.append(run)
    return out


def _parse_time(ts: str):
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts)  # 3.11+ reads the trailing Z
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


_RUN_NAME_RE = re.compile(r"^[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?$")


RUN_LOG_TAIL_LINES = 500


def get_reconciler_run(name: str):
    """One reconciler Job with its pod and log tail, or None. Only Jobs carrying the
    reconciler's own label are ever returned - the receiver's Role covers every Job in the
    namespace, so this label check is what keeps the Activity page from becoming a viewer
    (or, via delete_reconciler_runs, a remover) of other Jobs."""
    if not _RUN_NAME_RE.match(name or ""):
        return None
    k = kube.get_kube()
    try:
        job = k.get_job(CR_NAMESPACE, name)
    except Exception:  # noqa: BLE001 - keeps the original behaviour: any failure reads as "not found"
        return None
    if job is None:
        return None
    if job.get("metadata", {}).get("labels", {}).get(_RUN_LABEL_KEY) != _RUN_LABEL_VALUE:
        return None
    status = job.get("status", {})
    outcome = _job_outcome(status)
    pod_name, pod_phase, exit_info, container, logs = "", "", "", "", ""
    try:
        pod_items = k.list_pods(CR_NAMESPACE, f"job-name={name}")
    except Exception:  # noqa: BLE001 - the run is still worth showing without its pods
        pod_items = []
    if pod_items:
        pod = pod_items[-1]
        pod_name = pod["metadata"]["name"]
        pod_phase = pod.get("status", {}).get("phase", "")
        containers = pod.get("spec", {}).get("containers", [])
        container = containers[0]["name"] if containers else ""
        for cs in pod.get("status", {}).get("containerStatuses", []):
            term = (cs.get("state") or {}).get("terminated")
            if cs.get("name") == container and term:
                exit_info = f"exit code {term.get('exitCode')}" + (f" ({term['reason']})" if term.get("reason") else "")
        try:
            logs = k.pod_log_tail(CR_NAMESPACE, pod_name, container=container, tail_lines=RUN_LOG_TAIL_LINES)
        except Exception as e:  # noqa: BLE001 - shown in place of the logs
            logs = f"(logs unavailable: {str(e).strip()[:200]})"
    return {
        "name": name, "outcome": outcome, "startTime": status.get("startTime", ""),
        "completionTime": status.get("completionTime", ""), "created": job["metadata"].get("creationTimestamp", ""),
        "conditions": [f"{c.get('type')}: {c.get('reason', '') or c.get('status', '')}" for c in status.get("conditions", [])],
        "message": next((c.get("message", "") for c in status.get("conditions", []) if c.get("message")), ""),
        "attempts": len(pod_items), "failedPods": status.get("failed", 0),
        "pod": pod_name, "podPhase": pod_phase, "exit": exit_info, "logs": logs,
    }


def delete_reconciler_runs(names: list) -> tuple:
    """Delete finished reconciler Jobs (their pods and logs go with them). Never a running
    Job, never a Job without the reconciler label. Returns (deleted, skipped)."""
    deleted, skipped = [], []
    for name in names:
        run = get_reconciler_run(name)
        if run is None or run["outcome"] == "running":
            skipped.append(name)
            continue
        try:
            kube.get_kube().delete_job(CR_NAMESPACE, name)
            deleted.append(name)
        except Exception:  # noqa: BLE001 - reported as skipped, like a failed kubectl delete
            skipped.append(name)
    return deleted, skipped
