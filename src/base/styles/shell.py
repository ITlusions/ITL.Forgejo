"""Page shell: top bar, sidebar (full and collapsed), content column, breadcrumbs, title bar, command bar."""

from .registry import register_base

CSS = """
    /* ── Top bar ─────────────────────────────────────── */
    .topbar { position: fixed; top: 0; left: 0; right: 0; height: var(--topbar-h); z-index: 100;
      background: var(--header-bg); color: #fff; display: flex; align-items: center; gap: 10px; padding: 0 12px; }
    .brand { display: flex; align-items: center; gap: 8px; color: #fff; font-family: var(--heading-font);
      font-weight: 800; font-size: 1.05rem; letter-spacing: .02em; white-space: nowrap; }
    .brand:hover { text-decoration: none; }
    .brand i { color: var(--accent); font-size: 1.15rem; }
    .brand-logo { width: 26px; height: 26px; border-radius: 6px; display: block; flex-shrink: 0; }
    .org-chip { display: inline-flex; align-items: center; gap: 6px; color: #c8c8c8; font-size: .75rem;
      border-left: 1px solid #444; padding-left: 10px; white-space: nowrap; }
    .top-search { flex: 1 1 auto; max-width: 460px; margin: 0 auto 0 12px; height: 32px; display: flex; align-items: center; gap: 8px;
      background: var(--header-input); border: 1px solid var(--header-line); border-radius: var(--radius-sm); padding: 0 10px; min-width: 0; }
    .top-search:focus-within { border-color: var(--accent); }
    .top-search i { color: #bbb; font-size: .85rem; }
    .top-search input { flex: 1; min-width: 0; height: 100%; background: transparent; border: 0; outline: 0; padding: 0; color: #fff; font: inherit; font-size: .84rem; }
    .top-search input:focus { outline: 0; border: 0; }
    .top-search input::placeholder { color: #b5b5b5; }
    .kbd { font-family: var(--mono); font-size: .68rem; border: 1px solid #555; border-radius: 4px; padding: 0 5px; color: #bbb; white-space: nowrap; }
    .top-right { margin-left: auto; display: flex; align-items: center; gap: 4px; color: #eee; font-size: .82rem; }
    .top-right a { color: #eee; }
    .avatar { width: 28px; height: 28px; border-radius: 50%; background: var(--accent); color: var(--ink);
      display: inline-flex; align-items: center; justify-content: center; font-weight: 700; font-size: .7rem; flex-shrink: 0; }
    .user-chip { display: flex; align-items: center; gap: 8px; padding: 2px 6px; border-radius: var(--radius-sm); min-width: 0; }
    .user-t { display: flex; flex-direction: column; font-size: .75rem; line-height: 1.2; min-width: 0; }
    .user-t > span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .user-t small { color: #c8c8c8; font-size: .69rem; }
    .bell { position: relative; background: none; border: 0; color: #fff; cursor: pointer; font-size: 1.05rem;
      width: 36px; height: 36px; border-radius: var(--radius-sm); display: inline-flex; align-items: center; justify-content: center; }
    .bell:hover { background: rgba(255,255,255,.1); }
    .bell .count { position: absolute; top: 2px; right: 0; background: var(--accent); color: var(--ink); font-size: .62rem; font-weight: 700;
      border-radius: 8px; padding: 0 4px; line-height: 16px; min-width: 16px; text-align: center; }
    .topbar :focus-visible { outline-color: var(--accent); }

    /* ── App layout ──────────────────────────────────── */
    .layout { display: flex; padding-top: var(--topbar-h); min-height: 100vh; }
    .sidebar { width: var(--sidebar-w); flex-shrink: 0; background: var(--sidebar-bg); border-right: 1px solid var(--line-soft);
      position: sticky; top: var(--topbar-h); height: calc(100vh - var(--topbar-h)); overflow-y: auto; padding: 10px 0 24px;
      display: flex; flex-direction: column; }
    .sidebar > * { flex: none; }
    .side-link { display: flex; align-items: center; gap: 10px; padding: 7px 16px; color: var(--text);
      border-left: 3px solid transparent; font-size: .88rem; }
    .side-link i { width: 16px; text-align: center; color: #777; }
    .side-link:hover { background: var(--hover); text-decoration: none; }
    .side-link.active { background: var(--active-bg); color: var(--active-text); border-left-color: var(--active-bar); font-weight: 600; }
    .side-link.active i { color: var(--active-text); }
    .side-label { font-size: .69rem; font-weight: 700; letter-spacing: .08em; text-transform: uppercase; color: var(--muted); padding: 14px 16px 4px; }
    .side-badge { margin-left: auto; font-size: .69rem; background: var(--hover); color: #555; border-radius: 10px; padding: 0 7px; }
    .side-badge.warn { background: var(--amber-bg); color: var(--amber); }
    .side-build { margin-top: auto; text-transform: none; letter-spacing: 0; font-weight: 400; }
    .side-toggle { display: flex; align-items: center; gap: 10px; width: calc(100% - 24px); margin: 0 12px 8px; padding: 7px 16px;
      background: transparent; border: 1px solid var(--line); border-radius: var(--radius-sm); color: var(--text); font: inherit; font-size: .88rem; cursor: pointer; }
    .side-toggle:hover { background: var(--hover); }
    .side-toggle i { width: 16px; text-align: center; color: #777; }
    html.side-min .sidebar { width: var(--sidebar-w-min); overflow-x: hidden; }
    html.side-min .side-link { justify-content: center; padding: 9px 0; }
    html.side-min .side-link span, html.side-min .side-toggle span, html.side-min .side-build { display: none; }
    html.side-min .side-label { height: 1px; padding: 0; margin: 8px 12px; background: var(--line-soft); font-size: 0; overflow: hidden; }
    html.side-min .side-toggle { width: 36px; margin: 0 10px 8px; justify-content: center; padding: 9px 0; }
    html.side-min .side-badge { display: none; }

    .content { flex: 1; min-width: 0; padding: 18px var(--gutter) 40px; }
    .flash { display: flex; gap: 8px; align-items: flex-start; background: var(--amber-bg); border: 1px solid var(--amber-line);
      border-radius: var(--radius); padding: 10px 14px; margin-bottom: 14px; font-size: .86rem; color: #5a4300; }

    /* ── Breadcrumbs, title bar, command bar (macros in _ui_macros.html) ── */
    .crumbs { display: flex; flex-wrap: wrap; gap: 4px; font-size: .78rem; color: var(--muted); margin-bottom: 6px; }
    .crumbs a { color: var(--muted); }
    .crumbs .sep { color: #999; }
    .titlebar { display: flex; align-items: flex-start; gap: 12px; margin-bottom: 14px; flex-wrap: wrap; }
    .titlebar .ti { width: 36px; height: 36px; border-radius: var(--radius); background: var(--ink); color: var(--accent);
      display: flex; align-items: center; justify-content: center; font-size: 1.1rem; flex: none; }
    .titlebar .tt { flex: 1; min-width: 0; }
    .titlebar h1 { overflow-wrap: anywhere; }
    .titlebar .sub { font-size: .78rem; color: var(--muted); margin-top: 2px; overflow-wrap: anywhere; }
    .titlebar .ta { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; margin-left: auto; }
    .cmd { display: flex; flex-wrap: wrap; align-items: center; gap: 2px; padding: 4px var(--gutter); margin: 0 calc(-1 * var(--gutter)) 16px;
      background: var(--surface); border-top: 1px solid var(--line-soft); border-bottom: 1px solid var(--line-soft); }
    .cbtn { font: inherit; cursor: pointer; color: #333; background: transparent; border: 0; height: var(--control-h); padding: 0 10px;
      display: inline-flex; align-items: center; gap: 7px; border-radius: 4px; font-size: .8rem; font-weight: 700; white-space: nowrap; }
    .cbtn:hover { background: var(--hover); text-decoration: none; }
    .cbtn i { color: var(--link); }
    .cbtn.danger, .cbtn.danger i { color: var(--red); }
    .csep { width: 1px; height: 20px; background: var(--line); margin: 0 6px; }

    /* ── Filter menu, phone menu button, search icon ── */
    .side-filter { display: flex; align-items: center; gap: 8px; margin: 0 12px 6px; padding: 0 10px; height: 32px;
      border: 1px solid var(--line); border-radius: var(--radius-sm); background: var(--surface); }
    .side-filter:focus-within { outline: 2px solid var(--focus); }
    .side-filter i { color: #777; font-size: .8rem; }
    .side-filter input { flex: 1; min-width: 0; height: 100%; border: 0; outline: 0; padding: 0; background: transparent; font: inherit; font-size: .84rem; }
    .side-filter input:focus { outline: 0; border: 0; }
    .side-group[hidden], .side-link[hidden], .side-empty[hidden] { display: none; }
    .side-empty { padding: 10px 16px; font-size: .82rem; color: var(--muted); }
    html.side-min .side-filter, html.side-min .side-empty { display: none; }
    .menu-btn, .top-search-btn { display: none; background: none; border: 0; color: #fff; cursor: pointer; font-size: 1.15rem;
      width: 36px; height: 36px; border-radius: var(--radius-sm); align-items: center; justify-content: center; flex: none; }
    .menu-btn:hover, .top-search-btn:hover { background: rgba(255,255,255,.1); }
    .side-scrim { display: none; }

    @media (max-width: 1000px) {
      .top-search { display: none; }
      .top-search-btn { display: inline-flex; }
    }
    @media (max-width: 720px) {
      :root { --gutter: 14px; }
      .menu-btn { display: inline-flex; }
      .brand { font-size: .95rem; }
      /* The sidebar becomes an overlay drawer (menu button in the top bar), always with labels. */
      .sidebar, html.side-min .sidebar { position: fixed; top: var(--topbar-h); left: 0; bottom: 0; height: auto; width: min(280px, 86vw);
        overflow-x: hidden; overflow-y: auto; z-index: 110; transform: translateX(-102%); transition: transform .18s ease;
        box-shadow: 8px 0 24px rgba(0,0,0,.2); }
      body.nav-open .sidebar { transform: none; }
      .side-scrim { position: fixed; inset: var(--topbar-h) 0 0 0; z-index: 105; background: rgba(0,0,0,.4); }
      body.nav-open .side-scrim { display: block; }
      .side-link, html.side-min .side-link { justify-content: flex-start; padding: 9px 16px; }
      .side-link span, html.side-min .side-link span { display: inline; }
      .side-toggle, html.side-min .side-toggle { display: none; }
      .side-build, html.side-min .side-build { display: block; }
      .side-label, html.side-min .side-label { height: auto; padding: 14px 16px 4px; margin: 0; background: transparent; font-size: .69rem; overflow: visible; }
      .side-badge, html.side-min .side-badge { display: inline-block; }
      html.side-min .side-filter { display: flex; }
      .org-chip, .user-t { display: none; }
      .titlebar .ta { margin-left: 0; width: 100%; }
    }
    @media (prefers-reduced-motion: reduce) { .sidebar { transition: none; } }
"""

register_base("shell", CSS)
