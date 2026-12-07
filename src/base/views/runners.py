"""Runners: fleet, pools, job queue, scope, registration, runner detail, the new-pool wizard, and the two
actions the portal can really do (scale a pool, restart runner pods)."""

from flask import Response, render_template

from base import portal
from base.layout import _ago
from base.portal import page, read_form, read_form_multi, require_manager
from base.services import audit, runner_pools
from base.services import runners as svc

# Importing the service registers the sidebar badge provider; named here to keep that import explicit.
SERVICES = (svc,)

TABS = [("fleet", "Runners", "/manage/runners"), ("pools", "Pools", "/manage/runners?tab=pools"),
        ("queue", "Job queue", "/manage/runners?tab=queue"), ("groups", "Groups & scope", "/manage/runners?tab=groups"),
        ("registration", "Registration", "/manage/runners?tab=registration")]
STATUS_FILTERS = [("", "All"), ("busy", "Busy"), ("idle", "Idle"), ("online", "Online (busy unknown)"),
                  ("starting", "Starting"), ("offline", "Offline")]
PLATFORMS = [("", "All"), ("Forgejo", "Forgejo")]
WIZARD_FIELDS = ("platform", "scope", "name", "image", "labels", "replicas", "capacity")


def _wizard(query: dict) -> str:
    snap_pools = []
    try:
        snap_pools = svc.load_pools()
    except svc.RunnersUnavailable:
        pass
    current = snap_pools[0] if snap_pools else None
    form = runner_pools.defaults(current)
    form.update({k: query[k] for k in WIZARD_FIELDS if k in query})
    try:
        step = min(max(int(query.get("step", "1")), 1), 4)
    except ValueError:
        step = 1
    errors = {}
    if "go" in query:  # a Next / Previous button was pressed on `step`
        if query["go"] == "prev":
            step = max(step - 1, 1)
        else:
            errors = runner_pools.validate(step, form) if step < 4 else {}
            if not errors:
                step = min(step + 1, 4)
    elif step > 1:  # reached by URL: never show a later step over invalid earlier ones
        bad = runner_pools.first_invalid_step(form)
        if bad and bad < step:
            step = bad
            errors = runner_pools.validate(bad, form)
    review = None
    if step == 4:
        release = current["release"] if current else runner_pools.DEFAULT_RELEASE
        review = {"values": runner_pools.values_snippet(form), "manifest": runner_pools.manifest(form, release=release),
                  "commands": runner_pools.commands(form, release=release),
                  "labels": runner_pools.parse_labels(form["labels"])[0]}
    return render_template("runners_new.html", form=form, step=step, errors=errors, steps=runner_pools.STEPS,
                           review=review, max_replicas=runner_pools.MAX_REPLICAS, max_capacity=runner_pools.MAX_CAPACITY,
                           namespace=svc.NAMESPACE, pool_exists=current is not None)


def _detail(query: dict) -> str:
    name = query.get("name", "")
    snap = svc.snapshot()
    runner = next((r for r in snap["runners"] if r["name"] == name), None)
    tab = query.get("tab", "overview")
    logs, logs_error, container = "", "", query.get("container", "runner")
    if runner and tab == "logs" and runner["managed"]:
        logs, logs_error = svc.pod_logs(runner["name"], container)
    if runner and runner["pod"]:
        runner["pod"]["ago"] = _ago(runner["pod"]["started"])
    return render_template("runners_detail.html", runner=runner, name=name, tab=tab, logs=logs, logs_error=logs_error,
                           container=container, containers=svc.LOG_CONTAINERS, kube_error=snap["kube_error"],
                           api_ok=snap["api_ok"], api_error=snap["api_error"])


@page("runners", "Runners")
def render_runners(identity: str, query: dict) -> str:
    view = query.get("view", "")
    if view == "new":
        return _wizard(query)
    if view == "detail":
        return _detail(query)
    tab = query.get("tab", "fleet")
    if tab not in {t[0] for t in TABS}:
        tab = "fleet"
    snap = svc.snapshot()
    status, platform = query.get("status", ""), query.get("platform", "")
    shown = [r for r in snap["runners"]
             if (not status or r["status"] == status) and (not platform or r["platform"] == platform)]
    for pool in snap["pools"]:
        pool["queue"] = svc.pool_queue(pool, snap["jobs"])
    queue = svc.queue_rows(snap["jobs"] or [], snap["pools"], snap["runners"]) if tab == "queue" else []
    return render_template(
        "runners.html", tab=tab, tabs=TABS, snap=snap, runners=shown, total=len(snap["runners"]), status=status,
        platform=platform, status_filters=STATUS_FILTERS, platforms=PLATFORMS, queue=queue,
        groups=svc.groups_rows(snap["pools"]), host=svc.instance_host(), namespace=svc.NAMESPACE,
        max_replicas=runner_pools.MAX_REPLICAS)


def _back(flash: str, tab: str):
    return portal.show("runners", flash=flash, query={"tab": tab})


def runners_scale():
    who = require_manager()
    if isinstance(who, Response):
        return who
    form = read_form()
    name, replicas = form.get("pool", "").strip(), form.get("replicas", "")
    ok, message, before, after = svc.scale_pool(name, replicas)
    if ok:
        audit.append_audit(who, "Scaled runner pool", f"{name}: {before} -> {after} replicas")
    return _back(message, "pools")


def runners_restart():
    who = require_manager()
    if isinstance(who, Response):
        return who
    names = [n.strip() for n in read_form_multi("pod") if n.strip()]
    if not names:
        return _back("Select at least one runner to restart - nothing done.", "fleet")
    done, problems = svc.restart_pods(names)
    for name in done:
        audit.append_audit(who, "Restarted runner pod", name)
    parts = []
    if done:
        parts.append(f"Restarted {len(done)} runner pod(s): {', '.join(done)}. Their Deployment recreates them and "
                     "jobs running on them are interrupted.")
    parts += problems
    return _back(" ".join(parts), "fleet")
