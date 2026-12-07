"""Pipelines portal pages: repositories with their workflows, central sources with their consumers,
the referenced actions and versions, a per-repo and a per-source detail page, and the scan trigger."""

import urllib.parse

from flask import Response, redirect, render_template, request
from markupsafe import Markup

from base.layout import _ago, _app_page
from base.portal import page, require_manager, respond
from base.services import pipeline_diagrams, pipelines
from base.services.audit import append_audit
from base.services.pipeline_parsers import STATUS_ORDER, short_ref

STATUS_PILL = {"Current": "pill-green", "Pinned": "pill-green", "Outdated": "pill-amber", "Floating": "pill-red",
               "Unresolved": "pill-red", "Unknown": "pill-neutral"}
TABS = [("repos", "Repositories", "bi-folder2-open"), ("central", "Central sources", "bi-box-seam"),
        ("actions", "Actions & versions", "bi-tags")]
ROW_LIMIT = 500


def _helpers() -> dict:
    return {"ago": _ago, "pill": STATUS_PILL, "ref_text": short_ref, "quote": lambda s: urllib.parse.quote(s, safe="")}


def _state():
    with pipelines._pipeline_scan_lock:
        s = pipelines._pipeline_scan
        return s["data"], s["running"], s["done"], s["total"]


def _url(query: dict, **over) -> str:
    params = {k: v for k, v in {**{k: query.get(k, "") for k in ("tab", "q", "status")}, **over}.items() if v}
    return "/manage/pipelines" + ("?" + urllib.parse.urlencode(params) if params else "")


@page("pipelines", "Pipelines")
def render_pipelines(identity: str, query: dict) -> str:
    pipelines.ensure_pipeline_scan()
    data, running, done, total = _state()
    tab = query.get("tab", "repos")
    tab = tab if tab in {t[0] for t in TABS} else "repos"
    if data is None:
        return render_template("pipelines.html", data=None, done=done, total=total, **_helpers())
    needle, want = query.get("q", "").strip().lower(), query.get("status", "")
    repos = [r for r in data["repos"] if r["workflows"] or r["actions"]]
    workflows = sum(len(r["workflows"]) for r in repos)
    counts = {s: sum(1 for r in repos for w in r["workflows"] for ref in w["refs"] if ref["status"] == s) for s in STATUS_ORDER}
    tiles = [("Repositories", len(repos), f"{workflows} workflows"),
             ("Central sources", len(data["central"]), f'{sum(len(c["consumers"]) for c in data["central"].values())} consumers'),
             ("Outdated", counts["Outdated"], "behind the latest tag"),
             ("Floating / unresolved", counts["Floating"] + counts["Unresolved"], "branch refs and SHAs without a tag")]
    rows = []
    if tab == "repos":
        rows = [r for r in repos if (not needle or needle in r["repo"].lower()) and (not want or r["status"] == want)]
    elif tab == "central":
        rows = [{"repo": k, **v} for k, v in sorted(data["central"].items()) if not needle or needle in k.lower()]
    else:
        rows = [{"repo": k, **v} for k, v in sorted({**data["external"], **data["central"]}.items()) if not needle or needle in k.lower()]
    return render_template("pipelines.html", data=data, running=running, done=done, total=total, tab=tab, tabs=TABS, tiles=tiles,
                           rows=rows[:ROW_LIMIT], shown=len(rows), query=query, want=want, statuses=STATUS_ORDER,
                           tab_url=lambda t: _url(query, tab=t, q="", status=""), **_helpers())


def _repo_entry(name: str):
    data = _state()[0]
    return next((r for r in (data or {"repos": []})["repos"] if r["repo"].lower() == name.lower()), None)


def repo_detail() -> Response:
    identity = require_manager()
    if isinstance(identity, Response):
        return identity
    entry = _repo_entry(request.args.get("name", ""))
    if entry is None:
        return respond(404, _app_page("Pipelines", "pipelines", identity,
                                      render_template("pipelines_missing.html", **_helpers())), content_type="text/html")
    diagrams = {w["path"]: Markup(pipeline_diagrams.workflow_diagram_svg(w)) for w in entry["workflows"]}
    body = render_template("pipelines_repo.html", entry=entry, diagrams=diagrams, **_helpers())
    return respond(200, _app_page(entry["repo"], "pipelines", identity, body), content_type="text/html")


def source_detail() -> Response:
    identity = require_manager()
    if isinstance(identity, Response):
        return identity
    name = request.args.get("name", "")
    data = _state()[0] or {"central": {}, "external": {}}
    lookup = {k.lower(): (k, v, True) for k, v in data["central"].items()}
    lookup.update({k.lower(): (k, v, False) for k, v in data["external"].items() if k.lower() not in lookup})
    found = lookup.get(name.lower())
    if found is None:
        return respond(404, _app_page("Pipelines", "pipelines", identity,
                                      render_template("pipelines_missing.html", **_helpers())), content_type="text/html")
    slug, info, is_central = found
    body = render_template("pipelines_source.html", slug=slug, info=info, central=is_central, **_helpers())
    return respond(200, _app_page(slug, "pipelines", identity, body), content_type="text/html")


def pipelines_scan() -> Response:
    identity = require_manager()
    if isinstance(identity, Response):
        return identity
    pipelines.ensure_pipeline_scan(force=True)
    append_audit(identity, "Started pipeline scan", "")
    return redirect("/manage/pipelines", code=303)
