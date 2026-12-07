"""Prometheus metrics in the text exposition format (0.0.4), without an extra dependency.

Two kinds of series:

- Request metrics, counted in this process as requests are served (one gunicorn worker, so one set of counters).
- State metrics, read from the Kubernetes API when Prometheus scrapes (CIIntegration phases, reconciler runs). The
  read is cached for a few seconds so several scrapers never multiply the API calls. A failed read sets
  ``ci_portal_source_up{source="kubernetes"}`` to 0 instead of reporting an empty cluster.

Label values are bounded on purpose: the route label is the URL rule (never the raw path), so a scanner hitting random
URLs cannot create new series.
"""

import threading
import time
from datetime import UTC, datetime

from base import version as build_version
from base.config.settings import CR_NAMESPACE
from base.services import credentials, kube, managers

CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"
STATE_CACHE_SECONDS = 10
# Reconciler runs are listed as the Activity page does, so the numbers agree with it.
RUN_LABEL = "app.kubernetes.io/name=ci-integration-reconciler"
DURATION_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)
PHASES = ("Ready", "Failed", "Pending", "Provisioning")
OUTCOMES = ("succeeded", "failed", "running")

_lock = threading.Lock()
_requests: dict[tuple, int] = {}
_durations: dict[tuple, list] = {}  # (method, route) -> [bucket counts..., sum, count]
_events: dict[tuple, int] = {}      # (event,) -> count, e.g. webhook results
_state_cache: dict = {"at": 0.0, "lines": []}
_started = time.time()


def _escape(value: str) -> str:
    return str(value).replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _labels(**labels) -> str:
    if not labels:
        return ""
    return "{" + ",".join(f'{k}="{_escape(v)}"' for k, v in labels.items()) + "}"


def observe_request(method: str, route: str, status: int, seconds: float) -> None:
    with _lock:
        key = (method, route, str(status))
        _requests[key] = _requests.get(key, 0) + 1
        row = _durations.setdefault((method, route), [0] * (len(DURATION_BUCKETS) + 1) + [0.0, 0])
        for i, bound in enumerate(DURATION_BUCKETS):
            if seconds <= bound:
                row[i] += 1
        row[len(DURATION_BUCKETS)] += 1  # +Inf bucket
        row[-2] += seconds
        row[-1] += 1


def count_event(event: str) -> None:
    """Count a named event, for example the result of a webhook delivery."""
    with _lock:
        _events[(event,)] = _events.get((event,), 0) + 1


def _request_lines() -> list:
    with _lock:
        requests = dict(_requests)
        durations = {k: list(v) for k, v in _durations.items()}
        events = dict(_events)
    lines = ["# HELP ci_portal_http_requests_total HTTP requests served, by method, route and status.",
             "# TYPE ci_portal_http_requests_total counter"]
    for (method, route, status), count in sorted(requests.items()):
        lines.append(f"ci_portal_http_requests_total{_labels(method=method, route=route, status=status)} {count}")
    lines += ["# HELP ci_portal_http_request_duration_seconds Time spent serving a request.",
              "# TYPE ci_portal_http_request_duration_seconds histogram"]
    for (method, route), row in sorted(durations.items()):
        for i, bound in enumerate(DURATION_BUCKETS):
            lines.append(f"ci_portal_http_request_duration_seconds_bucket{_labels(method=method, route=route, le=str(bound))} {row[i]}")
        lines.append(f"ci_portal_http_request_duration_seconds_bucket{_labels(method=method, route=route, le='+Inf')} {row[len(DURATION_BUCKETS)]}")
        lines.append(f"ci_portal_http_request_duration_seconds_sum{_labels(method=method, route=route)} {row[-2]:.6f}")
        lines.append(f"ci_portal_http_request_duration_seconds_count{_labels(method=method, route=route)} {row[-1]}")
    lines += ["# HELP ci_portal_events_total Named events handled by the portal.", "# TYPE ci_portal_events_total counter"]
    for (event,), count in sorted(events.items()):
        lines.append(f"ci_portal_events_total{_labels(event=event)} {count}")
    return lines


def _parse(ts: str):
    try:
        return datetime.fromisoformat(ts) if ts else None
    except ValueError:
        return None


def _state_lines() -> list:
    """Kubernetes-backed gauges. Reads the API directly, not the page helpers, because those turn a failure into an
    empty list and a metric must not say "no integrations" when it could not look."""
    lines = []
    up_kube, phase_counts, run_counts = 1, {}, {}
    last_start = last_duration = None
    try:
        client = kube.get_kube()
        for item in client.list_custom_objects(kube.CI_GROUP, kube.CI_VERSION, kube.CI_PLURAL, CR_NAMESPACE):
            phase = (item.get("status") or {}).get("phase") or "Pending"
            phase_counts[phase] = phase_counts.get(phase, 0) + 1
        for job in client.list_jobs(CR_NAMESPACE, RUN_LABEL):
            status = job.get("status") or {}
            outcome = "succeeded" if status.get("succeeded") else "failed" if status.get("failed") else "running"
            run_counts[outcome] = run_counts.get(outcome, 0) + 1
            start, end = _parse(status.get("startTime", "")), _parse(status.get("completionTime", ""))
            if start and (last_start is None or start > last_start):
                last_start = start
                last_duration = (end - start).total_seconds() if end else None
    except Exception:  # noqa: BLE001 - reported through the up gauge, never raised to the scraper
        up_kube = 0
    lines += ["# HELP ci_portal_source_up 1 when the portal could read the source on this scrape.",
              "# TYPE ci_portal_source_up gauge", f'ci_portal_source_up{{source="kubernetes"}} {up_kube}']
    if up_kube:
        lines += ["# HELP ci_portal_ciintegrations CIIntegration resources by phase.", "# TYPE ci_portal_ciintegrations gauge"]
        for phase in sorted(set(PHASES) | set(phase_counts)):
            lines.append(f"ci_portal_ciintegrations{_labels(phase=phase)} {phase_counts.get(phase, 0)}")
        lines += ["# HELP ci_portal_reconciler_jobs Reconciler Jobs still in the cluster, by outcome.",
                  "# TYPE ci_portal_reconciler_jobs gauge"]
        for outcome in OUTCOMES:
            lines.append(f"ci_portal_reconciler_jobs{_labels(outcome=outcome)} {run_counts.get(outcome, 0)}")
        if last_start:
            lines += ["# HELP ci_portal_reconciler_last_run_timestamp_seconds Start of the newest reconciler Job.",
                      "# TYPE ci_portal_reconciler_last_run_timestamp_seconds gauge",
                      f"ci_portal_reconciler_last_run_timestamp_seconds {last_start.timestamp():.0f}"]
        if last_duration is not None:
            lines += ["# HELP ci_portal_reconciler_last_run_duration_seconds Duration of the newest finished reconciler Job.",
                      "# TYPE ci_portal_reconciler_last_run_duration_seconds gauge",
                      f"ci_portal_reconciler_last_run_duration_seconds {last_duration:.0f}"]
    try:
        manager_count = len(managers.read_managers() or [])
    except Exception:  # noqa: BLE001 - optional series
        manager_count = None
    lines += ["# HELP ci_portal_github_app_configured 1 when the GitHub App credentials Secret is complete.",
              "# TYPE ci_portal_github_app_configured gauge",
              f"ci_portal_github_app_configured {1 if credentials.github_app_configured() else 0}"]
    if manager_count is not None:
        lines += ["# HELP ci_portal_managers Users and teams allowed to use /setup and /manage.", "# TYPE ci_portal_managers gauge",
                  f"ci_portal_managers {manager_count}"]
    return lines


def _cached_state_lines() -> list:
    now = time.monotonic()
    with _lock:
        if _state_cache["lines"] and now - _state_cache["at"] < STATE_CACHE_SECONDS:
            return list(_state_cache["lines"])
    lines = _state_lines()
    with _lock:
        _state_cache.update(at=now, lines=lines)
    return lines


def render() -> str:
    info = build_version.info()
    lines = ["# HELP ci_portal_build_info Build of the running image; the value is always 1.", "# TYPE ci_portal_build_info gauge",
             f"ci_portal_build_info{_labels(version=info.get('version', ''), revision=info.get('revision', ''))} 1",
             "# HELP ci_portal_process_start_time_seconds Start of this process, Unix time.",
             "# TYPE ci_portal_process_start_time_seconds gauge", f"ci_portal_process_start_time_seconds {_started:.0f}",
             "# HELP ci_portal_scrape_time_seconds Unix time of this scrape.", "# TYPE ci_portal_scrape_time_seconds gauge",
             f"ci_portal_scrape_time_seconds {datetime.now(UTC).timestamp():.0f}"]
    lines += _request_lines() + _cached_state_lines()
    return "\n".join(lines) + "\n"


def reset() -> None:
    """For tests: forget counted requests and the cached state read."""
    with _lock:
        _requests.clear()
        _durations.clear()
        _events.clear()
        _state_cache.update(at=0.0, lines=[])
