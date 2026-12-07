"""Runners: the Forgejo Actions runner pool(s) running in Kubernetes, plus Forgejo's own runner list.

Sources, in order of trust:
  * Kubernetes (namespace ``forgejo-runners``): the runner Deployment(s) are the pools, every pod is one
    runner (the chart names the runner after its pod). Needs RBAC the portal does not have by default;
    a 403 is reported as "portal lacks permission", never as "no runners".
  * Forgejo admin API (``runners_api``): busy/idle/offline, version, labels, scope, waiting jobs. Only with
    an administrator token; otherwise those fields are unknown and the page says so.
Nothing here invents a number: unknown stays ``None``.
"""

import os
import re
import urllib.parse

from kubernetes.client.exceptions import ApiException

from base.config.settings import HOMEPAGE_URL
from base.services import kube, nav_counts, runners_api
from base.services.runner_pools import DEFAULT_IMAGE, DEFAULT_RELEASE, MAX_REPLICAS

NAMESPACE = os.environ.get("RUNNERS_NAMESPACE", "forgejo-runners")
LOG_TAIL_LINES = 300
LOG_CONTAINERS = ("runner", "dind")
POOL_SUFFIX = "-actions-runner"
RUNNER_CONTAINER = "runner"

# Redacts anything that looks like a credential in log text before it reaches a page.
_SECRET_RE = re.compile(r"(?i)(token|secret|password|authorization)([\"'=:\s]+)([A-Za-z0-9_\-.+/=]{8,})")
_LONG_HEX_RE = re.compile(r"\b[0-9a-fA-F]{32,}\b")


class RunnersUnavailable(Exception):
    """Kubernetes could not be read; ``str()`` is a sentence for the page."""


def _kube_problem(exc: Exception) -> str:
    if isinstance(exc, ApiException) and exc.status in (401, 403):
        return (f"The portal lacks permission to read the {NAMESPACE} namespace. "
                "Ask a platform admin to grant the portal read access to pods, deployments and configmaps there.")
    if isinstance(exc, ApiException):
        return f"Kubernetes answered HTTP {exc.status} while reading {NAMESPACE}."
    return f"Kubernetes could not be read ({type(exc).__name__})."


def redact(text: str) -> str:
    return _LONG_HEX_RE.sub("[redacted]", _SECRET_RE.sub(r"\1\2[redacted]", text or ""))


def parse_config(text: str) -> tuple:
    """(label_specs, capacity) from the runner config.yaml the chart renders. A line scanner, not a
    YAML parser, because the file is chart-generated and the portal takes no new dependency."""
    labels, capacity, in_labels = [], None, False
    for line in (text or "").splitlines():
        stripped = line.strip()
        if stripped.startswith("capacity:"):
            try:
                capacity = int(stripped.split(":", 1)[1])
            except ValueError:
                pass
        in_labels = in_labels and stripped.startswith("- ") or stripped == "labels:"
        if in_labels and stripped.startswith("- "):
            labels.append(stripped[2:].strip().strip("\"'"))
    return labels, capacity


def label_names(specs) -> list:
    return [s.split(":", 1)[0] for s in specs]


def _container_ready(pod: dict) -> bool:
    statuses = (pod.get("status") or {}).get("containerStatuses") or []
    return bool(statuses) and all(s.get("ready") for s in statuses)


def pod_view(pod: dict) -> dict:
    meta, status = pod.get("metadata") or {}, pod.get("status") or {}
    containers = {s.get("name"): s for s in status.get("containerStatuses") or []}
    spec_containers = {c.get("name"): c for c in (pod.get("spec") or {}).get("containers") or []}
    runner_image = (spec_containers.get(RUNNER_CONTAINER) or {}).get("image", "")
    return {
        "name": meta.get("name", ""), "phase": status.get("phase", "Unknown"), "ready": _container_ready(pod),
        "restarts": sum(int(s.get("restartCount") or 0) for s in containers.values()),
        "started": status.get("startTime") or meta.get("creationTimestamp") or "",
        "node": (pod.get("spec") or {}).get("nodeName", ""), "image": runner_image,
        "version": runner_image.rpartition(":")[2] if ":" in runner_image else "",
        "containers": {n: bool(s.get("ready")) for n, s in containers.items()},
        "deleting": bool(meta.get("deletionTimestamp")),
    }


def _selector_matches(selector: dict, labels: dict) -> bool:
    return bool(selector) and all(labels.get(k) == v for k, v in selector.items())


def _release_of(deployment_name: str) -> str:
    return deployment_name[:-len(POOL_SUFFIX)] if deployment_name.endswith(POOL_SUFFIX) else DEFAULT_RELEASE


def load_pools() -> list:
    """Pools (one per Deployment in the runners namespace) with their pods. Raises RunnersUnavailable."""
    try:
        k = kube.get_kube()
    except Exception as e:  # no cluster config (CI, local dev) must read as "unavailable", not a 500
        raise RunnersUnavailable(_kube_problem(e)) from e
    try:
        deployments = k.list_deployments(NAMESPACE)
        pods = k.list_pods(NAMESPACE)
    except Exception as e:
        raise RunnersUnavailable(_kube_problem(e)) from e
    pools = []
    for dep in deployments:
        meta, spec, status = dep.get("metadata") or {}, dep.get("spec") or {}, dep.get("status") or {}
        name = meta.get("name", "")
        release = _release_of(name)
        specs, capacity = [], None
        try:
            cm = k.get_configmap(NAMESPACE, f"{name}-config")
            specs, capacity = parse_config(((cm or {}).get("data") or {}).get("config.yaml", ""))
        except Exception:  # noqa: BLE001 - labels become "unknown", the pool is still listed
            specs = []
        selector = (spec.get("selector") or {}).get("matchLabels") or {}
        mine = [pod_view(p) for p in pods if _selector_matches(selector, (p.get("metadata") or {}).get("labels") or {})]
        containers = ((spec.get("template") or {}).get("spec") or {}).get("containers") or []
        image = next((c.get("image", "") for c in containers if c.get("name") == RUNNER_CONTAINER), DEFAULT_IMAGE)
        pools.append({"name": name, "release": release, "desired": int(spec.get("replicas") or 0),
                      "ready": int(status.get("readyReplicas") or 0), "labels": label_names(specs),
                      "label_specs": specs, "labels_known": bool(specs), "capacity": capacity, "image": image,
                      "pods": mine, "platform": "Forgejo", "scope": "instance",
                      "max_replicas": MAX_REPLICAS})
    return pools


def instance_host() -> str:
    return urllib.parse.urlparse(HOMEPAGE_URL).netloc or HOMEPAGE_URL


def _api_scope(r: dict) -> str:
    if r.get("repo_id"):
        return f"repository #{r['repo_id']}"
    if r.get("owner_id"):
        return f"owner #{r['owner_id']}"
    return "instance"


def _status_of(pod: dict | None, api: dict | None) -> tuple:
    """(key, label, tone). The API decides busy/idle/offline when present; a pod alone only proves it is up."""
    if api is not None:
        key = {"active": "busy", "idle": "idle"}.get(api.get("status"), "offline")
        return key, {"busy": "Busy", "idle": "Idle", "offline": "Offline"}[key], \
            {"busy": "blue", "idle": "green", "offline": "neutral"}[key]
    if pod is None:
        return "unknown", "Unknown", "neutral"
    if pod["deleting"]:
        return "starting", "Stopping", "amber"
    if pod["ready"]:
        return "online", "Online", "green"
    if pod["phase"] in ("Pending", "Running"):
        return "starting", "Starting", "amber"
    return "offline", "Offline", "red"


def build_fleet(pools: list, api_runners: list | None) -> list:
    """One entry per runner: every pod of every pool, plus API runners that have no pod (unmanaged)."""
    by_name = {r.get("name"): r for r in api_runners or []}
    host = instance_host()
    runners, seen = [], set()
    for pool in pools:
        for pod in pool["pods"]:
            api = by_name.get(pod["name"])
            key, label, tone = _status_of(pod, api)
            seen.add(pod["name"])
            runners.append({
                "name": pod["name"], "platform": "Forgejo", "managed": True, "pool": pool["name"], "pod": pod,
                "scope": f"{host} - {_api_scope(api)}" if api else f"{host} - instance (registered with the instance token)",
                "labels": (api or {}).get("labels") or pool["labels"],
                "status": key, "status_label": label, "tone": tone, "version": (api or {}).get("version", ""),
                "api_id": (api or {}).get("id")})
    for name, api in by_name.items():
        if name in seen:
            continue
        key, label, tone = _status_of(None, api)
        runners.append({"name": name or f"runner-{api.get('id')}", "platform": "Forgejo", "managed": False,
                        "pool": "", "pod": None, "scope": f"{host} - {_api_scope(api)}",
                        "labels": api.get("labels") or [], "status": key, "status_label": label, "tone": tone,
                        "version": api.get("version", ""), "api_id": api.get("id")})
    return runners


def tiles(runners: list, api_ok: bool, jobs: list | None) -> dict:
    """Counts for the fleet tiles. Busy and idle are None when only pods are known."""
    online = [r for r in runners if r["status"] in ("busy", "idle", "online")]
    return {"online": len(online),
            "busy": sum(r["status"] == "busy" for r in runners) if api_ok else None,
            "idle": sum(r["status"] == "idle" for r in runners) if api_ok else None,
            "offline": sum(r["status"] == "offline" for r in runners),
            "queued": len(jobs) if jobs is not None else None}


def snapshot() -> dict:
    """Everything the pages need, in one go. ``kube_error`` set means no pools could be read."""
    out = {"pools": [], "runners": [], "kube_error": "", "api_error": "", "jobs": None, "jobs_error": ""}
    try:
        out["pools"] = load_pools()
    except RunnersUnavailable as e:
        out["kube_error"] = str(e)
    api_runners, out["api_error"] = runners_api.list_runners()
    out["jobs"], out["jobs_error"] = runners_api.waiting_jobs() if api_runners is not None else (None, out["api_error"])
    out["api_ok"] = api_runners is not None
    out["runners"] = build_fleet(out["pools"], api_runners)
    out["tiles"] = tiles(out["runners"], out["api_ok"], out["jobs"])
    return out


def queue_rows(jobs: list, pools: list, runners: list) -> list:
    """Waiting jobs with the runs-on labels checked against what any pool or runner offers."""
    offered = {name for p in pools for name in p["labels"]}
    offered |= {label_names([lab])[0] for r in runners for lab in r["labels"]}
    rows = []
    for job in jobs:
        wanted = [str(label) for label in job.get("runs_on") or []]
        missing = [label for label in wanted if label not in offered]
        rows.append({"name": job.get("name") or f"job #{job.get('id')}", "repo": runners_api.repo_label(job.get("repo_id")),
                     "runs_on": wanted, "url": job.get("html_url", ""), "missing": missing})
    return rows


def pool_queue(pool: dict, jobs: list | None) -> int | None:
    """Waiting jobs this pool could take (every runs-on label offered by it); None when jobs are unknown."""
    if jobs is None or not pool["labels_known"]:
        return None
    return sum(bool(j.get("runs_on")) and all(label in pool["labels"] for label in j["runs_on"]) for j in jobs)


def groups_rows(pools: list) -> list:
    return [{"pool": p["name"], "scope": f"instance - {instance_host()}",
             "warning": "Instance-wide: every repository on this Forgejo can use it"} for p in pools]


def find_runner(name: str) -> dict | None:
    return next((r for r in snapshot()["runners"] if r["name"] == name), None)


def pod_logs(pod: str, container: str) -> tuple:
    """(text, error) for a managed runner pod; the caller already checked the pod belongs to a pool."""
    if container not in LOG_CONTAINERS:
        container = RUNNER_CONTAINER
    try:
        return redact(kube.get_kube().pod_log_tail(NAMESPACE, pod, container=container, tail_lines=LOG_TAIL_LINES)), ""
    except Exception as e:  # noqa: BLE001
        return "", _kube_problem(e) if isinstance(e, ApiException) else f"Logs could not be read ({type(e).__name__})."


# -- actions ---------------------------------------------------------------------------------------

def scale_pool(name: str, replicas_text: str) -> tuple:
    """(ok, message, before, after). Validates against the discovered pool and the portal's bound."""
    try:
        pools = load_pools()
    except RunnersUnavailable as e:
        return False, str(e), None, None
    pool = next((p for p in pools if p["name"] == name), None)
    if pool is None:
        return False, f"No runner pool named {name!r}.", None, None
    try:
        target = int(str(replicas_text).strip())
    except ValueError:
        return False, "Replicas must be a whole number.", None, None
    if not 0 <= target <= MAX_REPLICAS:
        return False, f"Replicas must be between 0 and {MAX_REPLICAS}.", None, None
    try:
        kube.get_kube().scale_deployment(NAMESPACE, name, target)
    except ApiException as e:
        if e.status in (401, 403):
            return False, (f"The portal lacks permission to scale {name}: it needs patch on "
                           f"deployments/scale in {NAMESPACE}. Nothing was changed."), None, None
        return False, f"Kubernetes refused the change (HTTP {e.status}). Nothing was changed.", None, None
    except Exception as e:  # noqa: BLE001
        return False, f"Kubernetes could not be reached ({type(e).__name__}). Nothing was changed.", None, None
    return True, f"Scaled {name} from {pool['desired']} to {target} replicas.", pool["desired"], target


def restart_pods(names: list) -> tuple:
    """(restarted, messages). Deletes each named pod that belongs to a pool; its Deployment recreates it."""
    try:
        pools = load_pools()
    except RunnersUnavailable as e:
        return [], [str(e)]
    owned = {pod["name"] for p in pools for pod in p["pods"]}
    done, problems = [], []
    for name in dict.fromkeys(names):
        if name not in owned:
            problems.append(f"{name}: not a managed runner pod, skipped")
            continue
        try:
            kube.get_kube().delete_pod(NAMESPACE, name)
            done.append(name)
        except ApiException as e:
            problems.append(f"{name}: the portal lacks permission to delete pods in {NAMESPACE}"
                            if e.status in (401, 403) else f"{name}: Kubernetes refused (HTTP {e.status})")
        except Exception as e:  # noqa: BLE001
            problems.append(f"{name}: Kubernetes could not be reached ({type(e).__name__})")
    return done, problems


def nav_count() -> int | None:
    """Sidebar badge: how many runner pods exist. None when unreadable or none (no false 0)."""
    try:
        return sum(len(p["pods"]) for p in load_pools()) or None
    except RunnersUnavailable:
        return None


nav_counts.register_provider("runners", nav_count)
