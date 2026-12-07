"""Portal stylesheets: a shared layer plus one module per page area.

Layout of this package
    registry.py     register / register_base / render_styles (the only logic)
    base.py         design tokens (CSS custom properties), reset, typography
    shell.py        top bar, sidebar, content column, breadcrumbs, title bar, command bar
    components.py   buttons, form controls, cards, tiles, tables, status pills, chips, banners, tab row, empty state
    overlays.py     dialogs, flyout, search palette, notifications popover, autocomplete list
    legacy.py       rules for pre-redesign markup, kept so unconverted pages still render
    <area>.py       one per page area, empty until its owner fills it:
                    public, dashboard, overview, integrations, account, activity, webhooks, audit,
                    reprovision, managers, configuration, packages, dialogs, diagnose, runners, identity, github_app,
                    forgejo_status, access_failures

Writing area CSS (the only thing a page agent edits here)
    Open your own ``<area>.py`` and put rules in its ``CSS`` string. Never edit the shared files.
    Use the tokens (``var(--accent)``, ``var(--line)``, ``var(--radius)``, ``var(--green)`` ...) and
    scope selectors under a class you own, e.g. ``.dash-runs``, so areas cannot collide.
    Area CSS loads after the shared layer, so a same-specificity rule of yours wins.

Which areas a page gets
    * Pages rendered through ``portal.show(key, ...)`` get the areas registered with ``pages=(key,)``
      automatically (dashboard.py registers ``pages=("dashboard",)`` and so on). Nothing to wire.
    * ``layout._page(...)`` (setup wizard, pre-auth pages) automatically gets the ``public`` area.
    * Anything else asks explicitly::

          layout._app_page(title, "integrations", identity, body, areas=("account",))
          layout._doc(title, body, areas=("public",))
          layout._page(title, body, areas=("dialogs",))

    Register an area once, in its module::

          from .registry import register
          register("account", CSS, pages=())          # pages=("key",) for automatic use

    A new area also needs its module name added to AREA_MODULES at the bottom of this file.

Design tokens
    Surfaces ``--canvas --surface --ink --text --muted --line --line-soft --hover``; brand ``--accent --accent-dark
    --header-bg --link``; nav ``--active-bg --active-text --active-bar``; status ``--green/-bg --red/-bg --amber/-bg
    --orange/-bg --info-blue --blue-bg``; geometry ``--radius --radius-sm --control-h --topbar-h --gutter``.

CSS classes (shared)
    Buttons ``.btn`` (primary yellow) ``.btn-outline`` ``.btn-ghost`` ``.btn-danger`` ``.btn-sm``; cards ``.card`` ``.card-title``
    ``.tile``; tables ``.tbl-wrap > table.data``; pills ``.pill .pill-green|red|amber|orange|blue|neutral``; ``.chip``; banners
    ``.banner .bad|.good|.wait``; ``.tabs > .tab(.active)``; ``.empty``; ``.grid-2`` ``.grid-3`` ``.tiles``.

Jinja macros (templates/_ui_macros.html)
    {% from "_ui_macros.html" import breadcrumbs, title_bar, command_bar, tab_row, card, empty_state, status_pill, flyout, dialog %}

    {{ title_bar("Integrations", subtitle="Repos onboarded to CI", icon="bi-diagram-3",
                 crumbs=[("Home", "/manage"), ("Integrations", None)]) }}
    {% call title_bar("Webhooks", icon="bi-broadcast") %}<a class="btn" href="/x">Action</a>{% endcall %}
        (caller block = right-hand action buttons; subtitle/crumbs optional)

    {{ tab_row([("overview", "Overview", "/manage/accounts?ns=a&name=b", "bi-info-circle"), ...], active="overview") }}

    {% call card("Needs attention (3)", link_href="/manage/activity", link_label="Activity") %}...{% endcall %}

    {{ empty_state("No integrations yet", "Create one from a repository.", icon="bi-inbox") }}
    {% call empty_state("Nothing here", icon="bi-inbox") %}<a class="btn" href="/x">Add</a>{% endcall %}

    {{ status_pill("Ready", "green") }}     tones: green red amber orange blue neutral (ok bad warn info also accepted)

    {% set foot %}<button class="btn" form="f">Save</button><button class="btn btn-outline" type="button" data-close>Cancel</button>{% endset %}
    {% call flyout("add-mgr", "Add manager", action="/manage/managers/add", foot=foot) %}...fields...{% endcall %}
    {% call dialog("del", "Delete 2 integrations?", action="/manage/x", foot=foot, icon="bi-exclamation-triangle-fill") %}...{% endcall %}
        Open with any element carrying ``data-open="add-mgr"``; close with ``data-close`` (backdrop click closes too).
        ``action`` wraps the dialog in a POST form, so submit buttons in ``foot`` submit it. Hidden inputs go in the body.

    Shared pieces for multi-page areas (same file):
        {{ stepper(["Basics", "Labels", "Review"], active=2) }}            generic wizard row ("Step 2 of 3")
        {{ essentials([("Status", "Ready"), ("Orgs", 2)], json_href="/x.json") }}   collapsible key/value block
        {{ check_row("ok", "Instance reachable", "HTTP 200", "Open", "/x") }}   state: ok bad warn wait none
        {{ fix_row("App not installed", "on ITlusions", "Install", href="/x") }}  or post="/x", fields={...}
        bulk selection: bulk_all(id) / bulk_item(id, name, value, label) / bulk_toolbar(id, "Delete", form=... | opens=...)
    Sidebar badges: base.services.nav_counts. CSV downloads: base.views.csv_export.csv_response.

Python helpers (base.layout)
    ``_phase_pill`` / ``_outcome_pill`` return status pills; ``_modal`` is the Python twin of the ``dialog`` macro.
"""

from importlib import import_module

from .registry import register, register_base, render_styles

# Importing a module registers its CSS. Shared layer first, in cascade order, then one module per page area.
# A new area needs one name added to AREA_MODULES.
SHARED_MODULES = ("base", "components", "legacy", "overlays", "shell")
AREA_MODULES = (
    "public", "dashboard", "overview", "integrations", "account", "activity", "webhooks", "audit",
    "reprovision", "managers", "configuration", "packages", "dialogs",
    "diagnose", "runners", "identity", "github_app", "forgejo_status", "access_failures",
)
for _name in SHARED_MODULES + AREA_MODULES:
    import_module(f"{__name__}.{_name}")

__all__ = ["register", "register_base", "render_styles"]
