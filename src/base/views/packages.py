"""Packages portal pages: the catalog, a per-package detail page and the scan trigger."""

import urllib.parse

from flask import Response, redirect, render_template, request
from markupsafe import Markup

from base.layout import _ago, _app_page, _when
from base.portal import page, require_manager, respond
from base.services import forgejo, package_diagrams, package_parsers, packages
from base.services.audit import append_audit

PKG_STATUS = {
    "in-sync": ("pill-green", "Published, in sync"),
    "source-ahead": ("pill-amber", "Source ahead"),
    "source-only": ("pill-red", "Source only"),
    "registry-only": ("pill-amber", "Registry only"),
}
CATALOG_ROW_LIMIT = 500
VALUES_LINE_LIMIT = 600


def _template_helpers() -> dict:
    """Relative-time helpers return ready, escaped HTML, so the templates mark them safe."""
    return {"when": lambda ts: Markup(_when(ts)), "ago": _ago}


def _detail_url(row: dict, with_owner: bool) -> str:
    url = f'/manage/packages/detail?type={urllib.parse.quote(row["type"])}&name={urllib.parse.quote(row["name"], safe="")}'
    if with_owner:
        url += f'&owner={urllib.parse.quote(row.get("owner", ""), safe="")}'
    return url


def _filter_url(query: dict, **overrides) -> str:
    params = {k: v for k, v in {**{k: query.get(k, "") for k in ("q", "type", "status", "owner")}, **overrides}.items() if v}
    return "/manage/packages" + ("?" + urllib.parse.urlencode(params) if params else "")


@page("packages", "Packages")
def render_packages(identity: str, query: dict) -> str:
    packages.ensure_package_scan()
    with packages._package_scan_lock:
        data, running = packages._package_scan["data"], packages._package_scan["running"]
        done, total = packages._package_scan["done"], packages._package_scan["total"]
    if data is None:
        return render_template("packages.html", data=None, done=done, total=total, **_template_helpers())
    rows = data["rows"]
    counts = {t: [r for r in rows if r["type"] == t] for t in forgejo.PACKAGE_TYPES}
    tiles = [{"label": label, "value": len(counts[t]), "published": sum(1 for r in counts[t] if r["published"]),
              "source_only": sum(1 for r in counts[t] if r["status"] == "source-only")}
             for t, label in forgejo.PACKAGE_TYPES.items()]
    registry_only = sum(1 for r in rows if r["status"] == "registry-only")
    want_type, want_status, want_owner = query.get("type", ""), query.get("status", ""), query.get("owner", "")
    needle = query.get("q", "").strip().lower()
    # The owner column only earns its space when more than one owner is present in the data.
    owners = sorted({r.get("owner", "") for r in rows if r.get("owner")}, key=str.lower)
    show_owner = len(owners) > 1
    shown = [r for r in rows
             if (not want_type or r["type"] == want_type) and (not want_status or r["status"] == want_status)
             and (not want_owner or r.get("owner", "").lower() == want_owner.lower())
             and (not needle or needle in r["name"].lower() or needle in r["repo"].lower())]
    table_rows = []
    for r in shown[:CATALOG_ROW_LIMIT]:
        cls, label = PKG_STATUS[r["status"]]
        table_rows.append({**r, "status_class": cls, "status_label": label, "detail_url": _detail_url(r, show_owner),
                           "show_source_version": bool(r["source_version"] and r["status"] == "source-ahead")})
    owner_chips = [{"label": "All owners", "url": _filter_url(query, owner=""), "active": not want_owner}] + [
        {"label": o, "url": _filter_url(query, owner=o), "active": o.lower() == want_owner.lower()} for o in owners]
    return render_template(
        "packages.html", data=data, running=running, done=done, total=total, tiles=tiles, registry_only=registry_only,
        query=query, type_options=[("", "All types")] + list(forgejo.PACKAGE_TYPES.items()), want_type=want_type,
        status_options=[("", "Any status")] + [(k, v[1]) for k, v in PKG_STATUS.items()], want_status=want_status,
        want_owner=want_owner, show_owner=show_owner, owner_chips=owner_chips, rows=table_rows, shown_count=len(shown),
        total_count=len(rows), **_template_helpers())


def _multiple_owners() -> bool:
    data = packages._package_scan["data"]
    return len({r.get("owner", "") for r in (data or {"rows": []})["rows"] if r.get("owner")}) > 1


def _find_row(ptype: str, name: str, owner: str):
    data = packages._package_scan["data"]
    return next((r for r in (data or {"rows": []})["rows"]
                 if r["type"] == ptype and r["name"].lower() == name.lower()
                 and (not owner or r.get("owner", "").lower() == owner.lower())), None)


def package_detail() -> Response:
    identity = require_manager()
    if isinstance(identity, Response):
        return identity
    if not request.query_string:
        return respond(404, "not found")
    q = dict(request.args)
    with packages._package_scan_lock:
        row = _find_row(q.get("type"), q.get("name", ""), q.get("owner", ""))
    if row is None:
        return respond(404, _app_page("Package", "packages", identity,
                                                           render_template("packages_detail_missing.html")), content_type="text/html")
    return respond(200, _app_page(row["name"], "packages", identity, _render_package_detail(row)), content_type="text/html")


def _render_package_detail(row: dict) -> str:
    cls, status_label = PKG_STATUS[row["status"]]
    repo = row["repo"]
    head = render_template("packages_detail_head.html", row=row, status_class=cls, status_label=status_label, repo=repo,
                           show_owner=_multiple_owners(), **_template_helpers())
    if not row["source"] or not repo:
        return head + render_template("packages_detail_nosource.html")
    org, _, repo_name = repo.partition("/")
    directory = row["path"].rsplit("/", 1)[0] if "/" in row["path"] else ""

    def join(name):
        return f"{directory}/{name}" if directory else name
    try:
        if row["type"] == "container":
            return head + _detail_container(packages.github_file_text(org, repo_name, row["path"]))
        if row["type"] == "helm":
            return head + _detail_helm(packages.github_file_text(org, repo_name, row["path"]),
                                       packages.github_file_text(org, repo_name, join("Chart.lock")),
                                       packages.github_file_text(org, repo_name, join("values.yaml")))
        return head + _detail_python(row, packages.github_file_text(org, repo_name, row["path"]))
    except Exception as e:  # noqa: BLE001 - show the reason instead of a blank page
        hint = " The GitHub App needs the `contents: read` permission." if "403" in str(e) else ""
        return head + render_template("packages_detail_error.html", error=str(e), hint=hint)


def _detail_container(text: str) -> str:
    info = package_parsers.parse_dockerfile(text)
    if not info["stages"]:
        return render_template("packages_detail_container.html", info=info)
    meta = info["meta"]
    meta_rows = [("Final base", info["stages"][-1]["base"]), ("Exposes", meta.get("expose", "—")), ("User", meta.get("user", "root (default)")),
                 ("Workdir", meta.get("workdir", "—")), ("Entrypoint", meta.get("entrypoint", "—")), ("Cmd", meta.get("cmd", "—")),
                 ("Healthcheck", "yes" if "healthcheck" in meta else "no"),
                 ("Layers (final / all stages)", f'{info["layers_final"]} / {info["layers_total"]}')]
    return render_template("packages_detail_container.html", info=info, meta_rows=meta_rows,
                           diagram=Markup(package_diagrams.dockerfile_diagram_svg(info["stages"])))


def _detail_helm(chart_text: str, lock_text: str, values_text: str) -> str:
    chart = package_parsers.parse_helm_chart(chart_text, lock_text, values_text)
    meta = chart["meta"]
    diagram = package_diagrams.dependency_diagram_svg(meta.get("name", "chart"), f'v{meta.get("version", "?")}', [
        (d.get("alias") or d.get("name", "?"), (d.get("repository", "") or "local").replace("https://", "").replace("oci://", "oci:// "),
         d.get("version", "")) for d in chart["deps"]])
    values_lines = chart["values"].splitlines()
    shown = "\n".join(values_lines[:VALUES_LINE_LIMIT]) + (
        f"\n# ... {len(values_lines) - VALUES_LINE_LIMIT} more lines" if len(values_lines) > VALUES_LINE_LIMIT else "")
    return render_template("packages_detail_helm.html", chart=chart, meta=meta, diagram=Markup(diagram),
                           values_line_count=len(values_lines), values_shown=shown)


def _detail_python(row: dict, text: str) -> str:
    proj = package_parsers.parse_python_project(text, row["path"])
    diagram = package_diagrams.dependency_diagram_svg(
        proj["name"] or row["name"], f'v{proj["version"] or "?"}',
        [(d["name"], d["marker"] or "runtime", d["spec"]) for d in proj["deps"]])
    files, files_error, file_infos = [], "", {}
    if row["published"]:
        files, files_error = forgejo.fetch_package_files("pypi", row["name"], row["published_version"], row.get("owner", ""))
        file_infos = {f.get("name", ""): package_parsers.parse_wheel_filename(f.get("name", "")) for f in files}
    return render_template("packages_detail_python.html", row=row, proj=proj, diagram=Markup(diagram), files=files,
                           files_error=files_error, file_infos=file_infos)


def packages_scan() -> Response:
    identity = require_manager()
    if isinstance(identity, Response):
        return identity
    packages.ensure_package_scan(force=True)
    append_audit(identity, "Started package scan", "")
    # Redirect (POST/redirect/GET): rendering the page here would leave the browser on
    # /manage/packages/scan, and the page's auto-refresh would GET that address -> 404.
    return redirect("/manage/packages", code=303)
