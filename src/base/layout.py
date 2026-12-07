"""Page shell and shared HTML helpers: navigation, top bar, sidebar, modal, wizard, PWA manifest.

The CSS lives in the ``base.styles`` package (shared layer plus one module per page area).

The tests pin the rendered pages against stored references (tests/snapshots), so a visual change shows up there.
"""

import html
import re
import urllib.parse
from datetime import UTC, datetime

from base.config.settings import ALLOWED_ORGS, MANIFEST_NAME
from base.services.credentials import github_app_configured
from base.services.github import app_jwt, install_url_for_org, resolve_org_ids
from base.styles import render_styles
from base.version import label as version_label

_HEAD_LINKS = """
  <link href="https://fonts.googleapis.com" rel="preconnect">
  <link href="https://fonts.googleapis.com/css2?family=Roboto:wght@400;500;700&family=Raleway:wght@600;700;800&family=JetBrains+Mono:wght@400;500&display=swap" rel="stylesheet">
  <link href="https://cdn.jsdelivr.net/npm/bootstrap-icons@1.11.3/font/bootstrap-icons.min.css" rel="stylesheet">"""


def _parse_ts(ts: str):
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _ago(ts: str, short: bool = False) -> str:
    dt = _parse_ts(ts)
    if dt is None:
        return "—"
    secs = int((datetime.now(UTC) - dt).total_seconds())
    if secs < 60:
        return "now" if short else "just now"
    mins, hours, days = secs // 60, secs // 3600, secs // 86400
    if short:
        return f"{mins}m" if mins < 60 else f"{hours}h" if hours < 24 else f"{days}d"
    if mins < 60:
        return f"{mins} min ago"
    if hours < 24:
        return f"{hours} hour{'s' if hours != 1 else ''} ago"
    return f"{days} day{'s' if days != 1 else ''} ago"


def _when(ts: str) -> str:
    """Relative time with the exact timestamp as a hover title."""
    return f'<span title="{html.escape(ts or "")}">{_ago(ts)}</span>'


def _phase_pill(phase: str) -> str:
    cls = "pill-green" if phase == "Ready" else "pill-red" if phase == "Failed" else "pill-amber"
    return f'<span class="pill {cls}">{html.escape(phase or "Pending")}</span>'


def _phase_dot(phase: str) -> str:
    cls = "green" if phase == "Ready" else "red" if phase == "Failed" else "amber"
    return f'<span class="dot {cls}"></span>'


def _outcome_pill(outcome: str) -> str:
    cls = {"succeeded": "pill-green", "failed": "pill-red"}.get(outcome, "pill-amber")
    return f'<span class="pill {cls}">{html.escape(outcome)}</span>'


def _ci_repo_label(ci: dict) -> str:
    org = ci.get("repoOrg", "")
    if ci.get("repoName"):
        return f"{org}/{ci['repoName']}"
    if ci.get("repoNames"):
        return f"{org}/{{{', '.join(ci['repoNames'])}}}"
    return f"{org}/*"


def _account_url(ci_ns: str, ci_name: str, tab: str = "") -> str:
    url = f"/manage/accounts?ns={urllib.parse.quote(ci_ns)}&name={urllib.parse.quote(ci_name)}"
    return url + (f"&tab={tab}" if tab else "")


def _flash_html(flash: str) -> str:
    return f'<div class="flash"><i class="bi bi-info-circle"></i><div>{html.escape(flash)}</div></div>' if flash else ""


def app_installed_on(org: str):
    """True/False whether this App has an installation on `org` (GET /orgs/{org}/installation
    with the App JWT - 404 means not installed), None when it can't be determined (App not
    configured yet, GitHub unreachable). Never raises - this only feeds status displays."""
    if not github_app_configured():
        return None
    try:
        req = urllib.request.Request(
            f"https://api.github.com/orgs/{org}/installation",
            headers={"Authorization": f"Bearer {app_jwt()}", "Accept": "application/vnd.github+json"},
        )
        with urllib.request.urlopen(req, timeout=5):
            return True
    except urllib.error.HTTPError as e:
        return False if e.code == 404 else None
    except Exception:  # noqa: BLE001 - status display only, see docstring
        return None


def _initials(identity: str) -> str:
    local = identity.split("@", 1)[0]
    parts = [p for p in re.split(r"[._\-]+", local) if p]
    if len(parts) >= 2:
        return (parts[0][0] + parts[1][0]).upper()
    return (local[:2] or "?").upper()


# ── Package discovery ───────────────────────────────────────
# Two sides, matched by (type, name): what is PUBLISHED in the Forgejo package registry
# (helm / container / pypi) and what the repos DEFINE in source (Chart.yaml, Dockerfile,
# pyproject.toml / setup.py). The published side needs a Forgejo token only for private
# packages; the source side needs the GitHub App's `contents: read` permission and fails closed
# (with a visible banner) until an org admin approves it. The scan runs in a background thread
# and is cached, so the page never blocks on hundreds of GitHub calls.


# Sidebar groups in display order: (group label, [(page key, href, label, bootstrap icon)]). An empty
# label means the group has no heading. Only pages that have a backend appear here.
_NAV_GROUPS = [
    ("", [
        ("dashboard", "/manage", "Dashboard", "bi-grid-1x2"),
        ("overview", "/manage/overview", "Overview", "bi-speedometer2"),
        ("activity", "/manage/activity", "Activity log", "bi-clock-history"),
        ("managers", "/manage/managers", "Access control (IAM)", "bi-people"),
        ("diagnose", "/manage/diagnose", "Diagnose and solve problems", "bi-heart-pulse"),
    ]),
    ("Settings", [
        ("integrations", "/manage/integrations", "Integrations", "bi-diagram-3"),
        ("runners", "/manage/runners", "Runners", "bi-cpu"),
        ("identity", "/manage/identity", "Identity", "bi-person-badge"),
        ("pipelines", "/manage/pipelines", "Pipelines", "bi-diagram-2"),
        ("packages", "/manage/packages", "Packages", "bi-box-seam"),
        ("configuration", "/manage/configuration", "Configuration", "bi-sliders"),
        ("github_app", "/manage/github-app", "GitHub App", "bi-github"),
        ("forgejo", "/manage/forgejo", "Forgejo", "bi-git"),
    ]),
    ("Monitoring", [
        ("webhooks", "/manage/webhooks", "Webhook deliveries", "bi-broadcast"),
        ("access_failures", "/manage/access-failures", "Access failures", "bi-shield-exclamation"),
        ("audit", "/manage/audit", "Audit log", "bi-journal-text"),
    ]),
    ("Automation", [
        ("reprovision", "/manage/reprovision", "Re-provision", "bi-arrow-repeat"),
    ]),
]
_NAV = [item for _label, items in _NAV_GROUPS for item in items]
_MANAGE_ROUTES = {href: key for key, href, _label, _icon in _NAV}
# Nav keys that carry a count badge; the number comes from base.services.nav_counts (same key).
# A badge in the "warn" tone is something that needs a look when non-zero.
_NAV_BADGES = {"integrations": "", "runners": "", "identity": "", "access_failures": "warn"}


def _with_time(item: dict, ts: str) -> dict:
    """Attach the source's own timestamp (``at``) and its relative form (``ago``) to a feed item.
    No timestamp, no keys: a time is never invented."""
    if _parse_ts(ts) is not None:
        item["at"] = ts
        item["ago"] = _ago(ts)
    return item


def _attention_items(cis: list) -> list:
    """What needs a human: failed or pending integrations, pending deletions, and orgs the
    App isn't installed on. Shared by the dashboard's "Needs attention" card and the
    notifications bell, so both always agree. Integration items carry ``at``/``ago`` from the
    resource's own timestamps (last reconcile for a failure, creation for a pending one); a pending
    deletion and the org items have no source timestamp and so none."""
    items = []
    for ci in sorted(cis, key=lambda c: c["name"]):
        if ci.get("deleteRequested"):
            items.append({"icon": "bi-trash3 warn", "title": ci["name"], "sub": "Deletion pending - access is revoked on the next reconcile",
                          "href": _account_url(ci["namespace"], ci["name"]), "action": "View"})
        elif ci["phase"] == "Failed":
            items.append(_with_time({"icon": "bi-x-circle bad", "title": ci["name"], "sub": (ci["message"] or "reconcile failed")[:140],
                                     "href": _account_url(ci["namespace"], ci["name"], "diagnose"), "action": "Diagnose"},
                                    ci.get("lastReconcileTime", "")))
        elif ci["phase"] != "Ready":
            items.append(_with_time({"icon": "bi-hourglass-split warn", "title": ci["name"], "sub": "Pending first reconcile",
                                     "href": _account_url(ci["namespace"], ci["name"]), "action": "View"},
                                    ci.get("age", "")))
    if not github_app_configured():
        items.append({"icon": "bi-exclamation-triangle warn", "title": "GitHub App", "sub": "Not configured yet",
                      "href": "/setup", "action": "Set up"})
    else:
        missing = [org for org in sorted(ALLOWED_ORGS) if app_installed_on(org) is False]
        org_ids = resolve_org_ids(missing) if missing else {}
        for org in missing:
            items.append({"icon": "bi-exclamation-triangle warn", "title": org, "sub": "GitHub App not installed on this org",
                          "href": install_url_for_org(org, org_ids), "action": "Install"})
    return items


def _search_items(cis: list) -> list:
    items = [{"group": "Integrations", "label": ci["name"], "sub": _ci_repo_label(ci), "icon": "bi-diagram-3",
              "href": _account_url(ci["namespace"], ci["name"])} for ci in sorted(cis, key=lambda c: c["name"])]
    items += [{"group": "Pages", "chip": "Page", "label": label, "sub": "", "icon": icon, "href": href}
              for _key, href, label, icon in _NAV]
    items += [
        {"group": "Actions", "label": "Re-provision repos", "sub": "", "icon": "bi-plus-lg", "href": "/manage/reprovision"},
        {"group": "Actions", "label": "Add manager", "sub": "", "icon": "bi-person-plus", "href": "/manage/managers#add"},
        {"group": "Actions", "label": "Export audit log (CSV)", "sub": "", "icon": "bi-download", "href": "/manage/audit.csv"},
        {"group": "Actions", "label": "GitHub App setup", "sub": "", "icon": "bi-github", "href": "/setup"},
    ]
    return items


def _topbar_html(identity: str = "", search: str = "") -> str:
    orgs = sorted(ALLOWED_ORGS)
    org_label = (orgs[0] + (f" +{len(orgs) - 1}" if len(orgs) > 1 else "")) if orgs else "no org"
    user_html = (
        f'<span class="user-chip" title="{html.escape(", ".join(orgs))}"><span class="avatar">{html.escape(_initials(identity))}</span>'
        f'<span class="user-t"><span>{html.escape(identity)}</span><small>{html.escape(org_label)}</small></span></span>'
        if identity else ""
    )
    bell = (
        '<button class="bell" type="button" id="bellBtn" title="Notifications" aria-label="Notifications" aria-haspopup="dialog">'
        '<i class="bi bi-bell" aria-hidden="true"></i><span class="count" id="bellCount" hidden></span></button>'
        if identity else ""
    )
    return f"""
<header class="topbar">
  <button class="menu-btn" type="button" id="menuBtn" aria-label="Open menu" aria-controls="mainNav" aria-expanded="false"><i class="bi bi-list" aria-hidden="true"></i></button>
  <a class="brand" href="/manage"><img class="brand-logo" src="/pwa-icon-192.png" alt="" width="26" height="26">{html.escape(MANIFEST_NAME)}</a>
  <form class="top-search" method="get" action="/manage/integrations" role="search">
    <i class="bi bi-search" aria-hidden="true"></i>
    <input type="text" name="q" id="topSearch" value="{html.escape(search)}" placeholder="Search integrations, repos, pages" aria-label="Search" autocomplete="off">
    <span class="kbd">Ctrl K</span>
  </form>
  <div class="top-right">
    <button class="icon-btn top-search-btn" type="button" id="topSearchBtn" title="Search" aria-label="Search"><i class="bi bi-search" aria-hidden="true"></i></button>
    {bell}
    {user_html}
  </div>
</header>"""


def _sidebar_html(active: str, counts: dict | None = None) -> str:
    """The navigation. ``counts`` maps a badge key to its number (None or missing: no badge); left
    out, the cached real counts from base.services.nav_counts are used."""
    if counts is None:
        from base.services import nav_counts
        counts = nav_counts.get_counts()

    def link(key, href, label, icon):
        cls = "side-link active" if key == active else "side-link"
        current = ' aria-current="page"' if key == active else ""
        n = counts.get(key) if key in _NAV_BADGES else None
        badge = ""
        if n is not None:
            tone = _NAV_BADGES[key]
            badge = f'<span class="side-badge{" warn" if tone and n else ""}" aria-label="{n} items">{n}</span>'
        return (f'<a class="{cls}" href="{href}" title="{label}"{current}>'
                f'<i class="bi {icon}" aria-hidden="true"></i><span>{label}</span>{badge}</a>')
    groups = "".join(
        '<div class="side-group">'
        + (f'<div class="side-label">{group}</div>' if group else "") + "".join(link(*item) for item in items)
        + "</div>"
        for group, items in _NAV_GROUPS
    )
    # Only shown for a build that set a version, so a local run renders the same as before.
    build = version_label()
    build_html = f'<div class="side-label side-build">{html.escape(build)}</div>' if build else ""
    return (
        '<nav class="sidebar" id="mainNav" aria-label="Main">'
        '<button class="side-toggle" type="button" id="sideToggle" aria-pressed="false" aria-label="Collapse sidebar" title="Collapse sidebar">'
        '<i class="bi bi-chevron-bar-left" aria-hidden="true"></i><span>Collapse</span></button>'
        '<label class="side-filter"><i class="bi bi-search" aria-hidden="true"></i>'
        '<input type="search" id="sideFilter" placeholder="Filter menu" aria-label="Filter menu" autocomplete="off"></label>'
        + groups
        + '<div class="side-empty" id="sideEmpty" hidden>No matching pages</div>'
        + build_html
        + "</nav>"
    )


PWA_THEME_COLOR = "#1d1d1d"
PWA_FILES = (
    "/manifest.webmanifest",
    "/pwa-icon-192.png",
    "/pwa-icon-512.png",
    "/pwa-icon-maskable-512.png",
)
# Makes the portal installable as an app ("Add to home screen" / "Install"). No service worker
# on purpose: the pages are live, SSO-gated data, so nothing should be cached for offline use.
PWA_MANIFEST = {
    "name": MANIFEST_NAME,
    "short_name": "CI Onboarding",
    "description": "Manage CI integrations, packages and reconciler runs.",
    "start_url": "/manage",
    "scope": "/",
    "display": "standalone",
    "background_color": PWA_THEME_COLOR,
    "theme_color": PWA_THEME_COLOR,
    "icons": [
        {"src": "/pwa-icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
        {"src": "/pwa-icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
        {"src": "/pwa-icon-maskable-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
    ],
}


def _doc(title: str, body: str, areas: tuple = (), page_key: str = "") -> str:
    """Full HTML document. ``areas`` / ``page_key`` select the page-area stylesheets (see base.styles)."""
    return f"""<!doctype html>
<html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)} · {html.escape(MANIFEST_NAME)}</title>
<link rel="icon" type="image/png" href="/favicon.png">
<link rel="manifest" href="/manifest.webmanifest">
<link rel="apple-touch-icon" href="/pwa-icon-192.png">
<meta name="theme-color" content="{PWA_THEME_COLOR}">
{_HEAD_LINKS}
{render_styles(page_key, tuple(areas))}
<script>try{{if(localStorage.getItem("itl.sideMin")==="1")document.documentElement.classList.add("side-min")}}catch(e){{}}</script>
</head><body>
{body}
</body></html>"""


def _modal(modal_id: str, title: str, body_html: str, foot_html: str, action: str = "") -> str:
    """A native <dialog>; opened by any element with data-open="<id>", closed by data-close.
    With `action`, the whole dialog is one POST form, so its buttons submit it."""
    inner = f"""<div class="modal-head"><h3>{html.escape(title)}</h3><button class="x" type="button" data-close aria-label="Close"><i class="bi bi-x-lg"></i></button></div>
<div class="modal-body">{body_html}</div>
<div class="modal-foot">{foot_html}</div>"""
    if action:
        inner = f'<form method="post" action="{action}" style="margin:0;">{inner}</form>'
    return f'<dialog class="modal" id="{modal_id}">{inner}</dialog>'


def _confirm_field(expected: str, button_id: str) -> str:
    """Type-to-confirm: the submit button stays disabled until `expected` is typed exactly."""
    return (f'<label class="field" style="margin-top:12px;"><span>Type <b style="color:var(--ink)">{html.escape(expected)}</b> to confirm</span>'
            f'<input type="text" autocomplete="off" data-confirm="{html.escape(expected)}" data-confirm-button="{button_id}"></label>')


_SHELL_JS = """
<dialog class="modal palette" id="palette" aria-label="Search">
  <input type="text" id="palQ" placeholder="Search integrations, pages and actions" autocomplete="off">
  <div class="pal-list" id="palList"></div>
</dialog>
<div class="notif" id="notifPanel" role="dialog" aria-label="Notifications" hidden><div class="notif-head">Notifications</div><div id="notifList"><div class="notif-head muted small" style="font-weight:400;">Loading&hellip;</div></div></div>
<script>
(function () {
  document.addEventListener("click", function (e) {
    var o = e.target.closest("[data-open]");
    if (o) { e.preventDefault(); document.getElementById(o.dataset.open).showModal(); }
    var c = e.target.closest("[data-close]");
    if (c) { e.preventDefault(); c.closest("dialog").close(); }
  });
  document.querySelectorAll("dialog").forEach(function (d) {
    d.addEventListener("click", function (e) { if (e.target === d) d.close(); });
  });
  document.querySelectorAll("[data-confirm]").forEach(function (inp) {
    var btn = document.getElementById(inp.dataset.confirmButton);
    btn.disabled = true;
    inp.addEventListener("input", function () { btn.disabled = inp.value.trim() !== inp.dataset.confirm; });
  });

  // Sidebar: full or icons only, remembered per browser
  var sideBtn = document.getElementById("sideToggle");
  if (sideBtn) {
    var root = document.documentElement;
    function syncSide() {
      var min = root.classList.contains("side-min");
      sideBtn.setAttribute("aria-pressed", min ? "true" : "false");
      var label = min ? "Expand sidebar" : "Collapse sidebar";
      sideBtn.setAttribute("aria-label", label); sideBtn.title = label;
      sideBtn.querySelector("i").className = "bi " + (min ? "bi-chevron-bar-right" : "bi-chevron-bar-left");
    }
    sideBtn.addEventListener("click", function () {
      root.classList.toggle("side-min");
      try { localStorage.setItem("itl.sideMin", root.classList.contains("side-min") ? "1" : "0"); } catch (e) {}
      syncSide();
    });
    syncSide();
  }

  // Phone: the menu button opens the sidebar as an overlay drawer (see the shell stylesheet)
  var menuBtn = document.getElementById("menuBtn"), scrim = document.getElementById("sideScrim");
  function setDrawer(open) {
    document.body.classList.toggle("nav-open", open);
    if (menuBtn) { menuBtn.setAttribute("aria-expanded", open ? "true" : "false"); menuBtn.setAttribute("aria-label", open ? "Close menu" : "Open menu"); }
  }
  if (menuBtn) {
    menuBtn.addEventListener("click", function () { setDrawer(!document.body.classList.contains("nav-open")); });
    if (scrim) scrim.addEventListener("click", function () { setDrawer(false); });
    document.addEventListener("keydown", function (e) { if (e.key === "Escape") setDrawer(false); });
    var navEl = document.getElementById("mainNav");
    if (navEl) navEl.addEventListener("click", function (e) { if (e.target.closest("a.side-link")) setDrawer(false); });
  }

  // Filter menu: hides nav entries (and groups left empty) that do not contain the typed text
  var filt = document.getElementById("sideFilter");
  if (filt) {
    filt.addEventListener("input", function () {
      var t = filt.value.trim().toLowerCase(), any = false;
      document.querySelectorAll(".sidebar .side-group").forEach(function (g) {
        var shownHere = 0;
        g.querySelectorAll(".side-link").forEach(function (a) {
          var hit = !t || a.textContent.toLowerCase().indexOf(t) !== -1;
          a.hidden = !hit; if (hit) shownHere++;
        });
        g.hidden = shownHere === 0; if (shownHere) any = true;
      });
      var empty = document.getElementById("sideEmpty"); if (empty) empty.hidden = any || !t;
    });
  }

  // Bulk selection (macros bulk_all / bulk_item / bulk_toolbar in _ui_macros.html): checkboxes and the
  // action button share one id; the counter and the button follow the number ticked.
  document.querySelectorAll("[data-bulk-action]").forEach(function (btn) {
    var id = btn.dataset.bulkAction;
    var items = Array.prototype.slice.call(document.querySelectorAll('input[data-bulk-item="' + id + '"]'));
    var all = document.querySelector('input[data-bulk-all="' + id + '"]');
    var counter = document.querySelector('[data-bulk-count="' + id + '"]');
    function update() {
      var n = items.filter(function (c) { return c.checked; }).length;
      if (counter) counter.textContent = n + " selected";
      btn.disabled = n === 0;
      var lab = btn.querySelector("[data-bulk-n]"); if (lab) lab.textContent = n ? " (" + n + ")" : "";
      if (all) { all.checked = n > 0 && n === items.length; all.indeterminate = n > 0 && n < items.length; }
    }
    if (all) all.addEventListener("change", function () { items.forEach(function (c) { c.checked = all.checked; }); update(); });
    items.forEach(function (c) { c.addEventListener("change", update); });
    update();
  });

  // Search palette (Ctrl/Cmd+K or the top search box)
  var pal = document.getElementById("palette"), q = document.getElementById("palQ"), list = document.getElementById("palList");
  var items = null, sel = 0, shown = [];
  function esc(t) { var d = document.createElement("div"); d.textContent = t; return d.innerHTML; }
  function render() {
    var t = q.value.trim().toLowerCase(), groups = {};
    shown = (items || []).filter(function (it) { return !t || (it.label + " " + (it.sub || "")).toLowerCase().indexOf(t) !== -1; }).slice(0, 40);
    if (sel >= shown.length) sel = 0;
    var html = "", last = null;
    shown.forEach(function (it, i) {
      if (it.group !== last) { html += '<div class="pal-group">' + esc(it.group) + "</div>"; last = it.group; }
      html += '<a class="pal-item' + (i === sel ? " sel" : "") + '" href="' + it.href + '"><i class="bi ' + it.icon + '"></i>' + esc(it.label) +
        (it.sub ? '<span class="sub">' + esc(it.sub) + "</span>" : "") +
        (it.chip ? '<span class="pal-chip">' + esc(it.chip) + "</span>" : "") + "</a>";
    });
    list.innerHTML = items === null ? '<div class="pal-group">Loading&hellip;</div>' : (html || '<div class="pal-group">No matches</div>');
  }
  function openPalette(prefill) {
    q.value = prefill || ""; sel = 0; pal.showModal(); render(); q.focus();
    if (items === null) fetch("/manage/search.json").then(function (r) { return r.json(); }).then(function (d) { items = d; render(); });
  }
  document.addEventListener("keydown", function (e) {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); openPalette(""); }
  });
  var top = document.getElementById("topSearch");
  if (top) top.addEventListener("focus", function () { top.blur(); openPalette(top.value); });
  var topBtn = document.getElementById("topSearchBtn");
  if (topBtn) topBtn.addEventListener("click", function () { openPalette(""); });
  q.addEventListener("input", function () { sel = 0; render(); });
  q.addEventListener("keydown", function (e) {
    if (e.key === "ArrowDown") { sel = Math.min(sel + 1, shown.length - 1); render(); e.preventDefault(); }
    if (e.key === "ArrowUp") { sel = Math.max(sel - 1, 0); render(); e.preventDefault(); }
    if (e.key === "Enter" && shown[sel]) { location.href = shown[sel].href; }
  });

  // Notifications
  var bell = document.getElementById("bellBtn"), panel = document.getElementById("notifPanel");
  if (bell) {
    fetch("/manage/notifications.json").then(function (r) { return r.json(); }).then(function (d) {
      var count = document.getElementById("bellCount");
      if (d.length) { count.textContent = d.length; count.hidden = false; }
      document.getElementById("notifList").innerHTML = d.length ? d.map(function (n) {
        return '<a href="' + n.href + '"><i class="bi ' + n.icon + '"></i><div><div>' + esc(n.title) + '</div><div class="n-sub">' + esc(n.sub) + "</div>" +
          (n.ago ? '<div class="n-when" title="' + esc(n.at || "") + '">' + esc(n.ago) + "</div>" : "") + "</div></a>";
      }).join("") : '<div class="notif-head muted small" style="font-weight:400;">Nothing needs attention.</div>';
    });
    bell.addEventListener("click", function (e) { e.stopPropagation(); panel.hidden = !panel.hidden; });
    document.addEventListener("click", function (e) { if (!panel.hidden && !panel.contains(e.target)) panel.hidden = true; });
  }
})();
</script>"""


def _app_page(title: str, active: str, identity: str, body_html: str, flash: str = "", search: str = "", areas: tuple = ()) -> str:
    """Authenticated portal shell: top bar + sidebar + content. The page area registered for
    ``active`` is included automatically; ``areas`` adds more (see base.styles)."""
    return _doc(title, f"""
{_topbar_html(identity, search)}
<div class="side-scrim" id="sideScrim"></div>
<div class="layout">
{_sidebar_html(active)}
<main class="content">{_flash_html(flash)}{body_html}</main>
</div>
{_SHELL_JS}""", areas=areas, page_key=active)


def _page(title: str, body_html: str, wide: bool = False, areas: tuple = ()) -> str:
    """Minimal shell for the setup wizard and the pre-auth pages (not authorized, signing in) -
    top bar with just the brand, centered content column, no portal navigation."""
    lowered = title.lower()
    in_setup = "github app" in lowered or MANIFEST_NAME.lower() in lowered
    right = '<a href="/manage">Exit setup</a>' if in_setup else ""
    width = ' style="max-width:820px"' if wide else ""
    return _doc(title, f"""
<header class="topbar">
  <a class="brand" href="/"><img class="brand-logo" src="/pwa-icon-192.png" alt="" width="24" height="24">{html.escape(MANIFEST_NAME)}</a>
  <div class="top-right">{right}</div>
</header>
<main class="setup-main"{width}>{body_html}</main>
<script>
document.addEventListener("click", function (e) {{
  var o = e.target.closest("[data-open]"); if (o) {{ e.preventDefault(); document.getElementById(o.dataset.open).showModal(); }}
  var c = e.target.closest("[data-close]"); if (c) {{ e.preventDefault(); c.closest("dialog").close(); }}
}});
</script>""", areas=areas, page_key="public")


_WIZARD_STEPS = ["Learn", "Create", "Install"]


def _wizard_html(active: int) -> str:
    """active is 1-indexed (1=Learn, 2=Create, 3=Install). A step before `active` renders
    done (filled dot + checkmark), the active step is highlighted, later steps are dimmed -
    same three steps always shown so the admin always knows where they are and what's left,
    rather than landing on an unexplained form or an unexplained checklist."""
    parts = []
    for i, label in enumerate(_WIZARD_STEPS, start=1):
        state = "done" if i < active else "active" if i == active else ""
        dot = "&#10003;" if i < active else str(i)
        parts.append(f'<div class="wizard-step {state}"><div class="dot">{dot}</div><div class="label">{label}</div></div>')
        if i < len(_WIZARD_STEPS):
            parts.append(f'<div class="wizard-line {"done" if i < active else ""}"></div>')
    return f'<div class="wizard">{"".join(parts)}</div>'


def _install_checklist_html(known_slug: str | None = None) -> str:
    """Shared by the fresh-creation confirmation page and a later /setup or /manage revisit
    (e.g. to install on an org added to allowedOrgs afterward) - both just need the install
    links. `known_slug` lets the fresh-creation caller pass the slug it just got back from
    GitHub directly, instead of reading it straight back from the mounted Secret volume -
    confirmed live that a brand-new key written to a Secret isn't visible on disk to this pod
    for roughly 60-90s (the same kubelet secret-sync lag that bit app_id earlier this session),
    so reading it back in the SAME request that just wrote it returned empty and broke every
    install link with a blank slug (https://github.com/apps//installations/new/...). A later
    revisit (no known_slug) has had plenty of time for the mount to catch up, so it still reads
    from the Secret as before."""
    orgs = sorted(ALLOWED_ORGS)
    org_ids = resolve_org_ids(orgs)
    # Checked by default - the common case is "install everywhere this receiver is configured
    # for". Each checkbox's own install link already targets that one org directly
    # (?target_id=...) when resolve_org_ids() found it, so ticking several and clicking once
    # opens one GitHub tab per org, each landing straight on that org's consent screen - not
    # GitHub's generic account-switcher. GitHub still has no API to actually grant the install
    # itself; this only removes the "find the right URL per org" busywork, not the consent
    # click itself.
    checkboxes_html = "".join(
        f'<li><label class="check"><input type="checkbox" class="org-check" value="{install_url_for_org(o, org_ids, known_slug)}" checked> '
        f'<code>{o}</code>{"" if o in org_ids else " (could not resolve - will use the generic picker)"}</label></li>'
        for o in orgs
    )
    return f"""
<details class="org-dropdown" open>
  <summary>Organizations to install on ({len(orgs)})</summary>
  <ul style="list-style:none; padding-left:0;">{checkboxes_html}</ul>
</details>
<button class="btn" type="button" onclick="
  document.querySelectorAll('.org-check:checked').forEach(function(cb) {{ window.open(cb.value, '_blank'); }});
">Install on checked orgs &rarr;</button>
<p class="muted small" style="margin-top:1rem;">Opens one GitHub tab per checked org
(your browser may ask to allow pop-ups for multiple) - pick "All repositories" in each so new
repos are covered automatically.</p>
<p>Once installed, creating a new repo in that org automatically sets up OIDC Trusted
Publishing and Consuming for it (write + read) - Zero Trust, no secrets to manage. No further
action here.</p>"""



