"""Page shell and shared HTML helpers: CSS, navigation, top bar, sidebar, modal, wizard, PWA manifest.

The tests pin the rendered pages against stored references (tests/snapshots), so a visual change shows up there.
"""

import html
import re
import urllib.parse
from datetime import UTC, datetime

from base.config.settings import ALLOWED_ORGS, MANIFEST_NAME
from base.services.credentials import github_app_configured
from base.services.github import app_jwt, install_url_for_org, resolve_org_ids
from base.version import label as version_label

_PAGE_STYLE = """
  <link href="https://fonts.googleapis.com" rel="preconnect">
  <link href="https://fonts.googleapis.com/css2?family=Roboto:wght@400;500;700&family=Raleway:wght@600;700;800&family=JetBrains+Mono:wght@400;500&display=swap" rel="stylesheet">
  <link href="https://cdn.jsdelivr.net/npm/bootstrap-icons@1.11.3/font/bootstrap-icons.min.css" rel="stylesheet">
  <style>
    :root {
      --font: "Roboto", system-ui, -apple-system, "Segoe UI", sans-serif;
      --heading-font: "Raleway", sans-serif;
      --mono: "JetBrains Mono", ui-monospace, SFMono-Regular, Consolas, monospace;
      --accent: #ffc451; --accent-dark: #f0ad1f; --ink: #1d1d1d; --text: #3f3f3f; --muted: #7a7a7a;
      --header-bg: #2d2d2d; --header-input: #3a3a3a; --line: #e6e6e6; --line-soft: #f0f0f0;
      --surface: #ffffff; --canvas: #ffffff; --sidebar-bg: #fafafa; --hover: #f2f2f2;
      --active-bg: #ffe8de; --active-text: #d63600;
      --green: #1e7e34; --green-bg: #e3f4e6; --green-bar: #3f9a52;
      --red: #c42b1c; --red-bg: #fde7e5; --amber: #9a6700; --amber-bg: #fff2cc;
      --link: #1f6feb; --info-blue: #1d4ed8;
      --topbar-h: 48px;
    }
    * { box-sizing: border-box; }
    html, body { margin: 0; }
    body { font-family: var(--font); color: var(--text); background: var(--canvas); font-size: 14px; line-height: 1.45; }
    a { color: var(--link); text-decoration: none; }
    a:hover { text-decoration: underline; }
    h1, h2, h3 { font-family: var(--heading-font); color: var(--ink); margin: 0; }
    h1 { font-size: 1.55rem; font-weight: 700; }
    h2 { font-size: 1.15rem; font-weight: 700; }
    h3 { font-size: 1rem; font-weight: 700; }
    code, .code { font-family: var(--mono); font-size: .78rem; background: #f3f3f3; color: #333;
      padding: .1rem .4rem; border-radius: 3px; }
    .muted { color: var(--muted); }
    .small { font-size: .82rem; }
    .mono { font-family: var(--mono); }

    /* ── Top bar ─────────────────────────────────────── */
    .topbar { position: fixed; top: 0; left: 0; right: 0; height: var(--topbar-h); z-index: 100;
      background: var(--header-bg); display: flex; align-items: center; gap: 14px; padding: 0 16px; }
    .brand { display: flex; align-items: center; gap: 8px; color: #fff; font-family: var(--heading-font);
      font-weight: 800; font-size: 1.02rem; white-space: nowrap; }
    .brand:hover { text-decoration: none; }
    .brand i { color: var(--accent); font-size: 1.15rem; }
    .org-chip { display: inline-flex; align-items: center; gap: 6px; color: #e9e9e9; font-size: .8rem;
      border: 1px solid #555; border-radius: 4px; padding: 3px 9px; white-space: nowrap; }
    .top-search { flex: 0 1 320px; display: flex; align-items: center; gap: 8px; background: var(--header-input);
      border-radius: 4px; padding: 0 10px; height: 30px; }
    .top-search i { color: #aaa; font-size: .8rem; }
    .top-search input { flex: 1; min-width: 0; background: transparent; border: 0; outline: 0; color: #fff; font: inherit; font-size: .82rem; }
    .top-search input::placeholder { color: #a5a5a5; }
    .top-right { margin-left: auto; display: flex; align-items: center; gap: 12px; color: #eee; font-size: .82rem; }
    .top-right a { color: #eee; }
    .avatar { width: 26px; height: 26px; border-radius: 50%; background: var(--accent); color: #1d1d1d;
      display: inline-flex; align-items: center; justify-content: center; font-weight: 700; font-size: .7rem; }

    /* ── App layout ──────────────────────────────────── */
    .layout { display: flex; padding-top: var(--topbar-h); min-height: 100vh; }
    .sidebar { width: 172px; flex-shrink: 0; background: var(--sidebar-bg); border-right: 1px solid var(--line);
      position: sticky; top: var(--topbar-h); height: calc(100vh - var(--topbar-h)); overflow-y: auto; padding: 10px 0; }
    .side-link { display: flex; align-items: center; gap: 10px; padding: 7px 16px; color: var(--text);
      border-left: 3px solid transparent; font-size: .88rem; }
    .side-link i { width: 16px; text-align: center; color: #666; }
    .side-link:hover { background: var(--hover); text-decoration: none; }
    .side-link.active { background: var(--active-bg); color: var(--active-text); border-left-color: var(--active-text); font-weight: 600; }
    .side-link.active i { color: var(--active-text); }
    .side-label { font-size: .66rem; font-weight: 700; letter-spacing: .06em; text-transform: uppercase;
      color: #9a9a9a; padding: 14px 16px 4px; }
    .content { flex: 1; min-width: 0; padding: 18px 24px 40px; }
    .page-head { display: flex; align-items: flex-end; justify-content: space-between; gap: 16px; flex-wrap: wrap; margin-bottom: 16px; }
    .eyebrow { font-size: .78rem; color: var(--muted); margin-bottom: 2px; }
    .actions { display: flex; gap: 8px; flex-wrap: wrap; }
    .flash { display: flex; gap: 8px; align-items: flex-start; background: #fff8e6; border: 1px solid #ffe2a1;
      border-radius: 6px; padding: 9px 12px; margin-bottom: 14px; font-size: .86rem; color: #5a4300; }

    /* ── Buttons & form controls ─────────────────────── */
    .btn { display: inline-flex; align-items: center; gap: 6px; padding: 7px 14px; border-radius: 4px; border: 1px solid transparent;
      background: var(--accent); color: #1d1d1d; font: inherit; font-weight: 600; font-size: .84rem; cursor: pointer; white-space: nowrap; }
    .btn:hover { background: var(--accent-dark); text-decoration: none; }
    .btn-outline { background: #fff; border-color: #d4d4d4; color: var(--text); font-weight: 500; }
    .btn-outline:hover { background: var(--hover); }
    .btn-ghost { background: #ececec; color: var(--text); font-weight: 500; }
    .btn-ghost:hover { background: #e0e0e0; }
    .btn-sm { padding: 4px 10px; font-size: .78rem; }
    .btn[disabled] { opacity: .5; cursor: not-allowed; }
    input[type=text], input[type=email], select, textarea { font: inherit; font-size: .86rem; color: var(--ink);
      border: 1px solid #cfcfcf; border-radius: 4px; padding: 6px 9px; background: #fff; }
    input[type=text]:focus, select:focus, textarea:focus { outline: none; border-color: var(--active-text); }
    label.field { display: flex; flex-direction: column; gap: 4px; font-size: .78rem; color: var(--muted); }
    .check { display: inline-flex; align-items: center; gap: 6px; font-size: .86rem; color: var(--text); }
    .check input { accent-color: var(--active-text); }
    .inline-form { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
    .inline-form input[type=text] { flex: 1; min-width: 200px; }
    .form-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px 16px; max-width: 640px; }
    .form-grid select, .form-grid input { width: 100%; }

    /* ── Cards, tiles, tables, pills ─────────────────── */
    .card { background: var(--surface); border: 1px solid var(--line); border-radius: 6px; padding: 16px 18px; }
    .card + .card { margin-top: 14px; }
    .card-title { display: flex; justify-content: space-between; align-items: center; gap: 10px; margin-bottom: 12px; }
    .grid-2 { display: grid; grid-template-columns: minmax(0, 1.35fr) minmax(0, 1fr); gap: 14px; margin-top: 14px; }
    .grid-2 > .card + .card { margin-top: 0; }
    .tiles { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; }
    .tile { background: #fff; border: 1px solid var(--line); border-left: 4px solid var(--accent); border-radius: 4px; padding: 12px 14px; }
    .tile.green { border-left-color: var(--green-bar); }
    .tile.red { border-left-color: var(--red); }
    .tile-label { font-size: .68rem; font-weight: 700; letter-spacing: .05em; text-transform: uppercase; color: #8a8a8a; }
    .tile-value { font-family: var(--heading-font); font-weight: 800; font-size: 1.6rem; color: var(--ink); line-height: 1.2; margin-top: 4px; }
    .tile.red .tile-value { color: var(--red); }
    .tile-sub { font-size: .76rem; color: var(--muted); }
    table.data { width: 100%; border-collapse: collapse; font-size: .86rem; }
    table.data th { text-align: left; font-size: .68rem; font-weight: 700; letter-spacing: .05em; text-transform: uppercase;
      color: #8a8a8a; background: #fafafa; padding: 8px 10px; border-bottom: 1px solid var(--line); }
    table.data td { padding: 8px 10px; border-bottom: 1px solid var(--line-soft); vertical-align: middle; }
    table.data tr:hover td { background: #fcfcfc; }
    table.kv th { width: 34%; }
    .pill { display: inline-block; font-size: .66rem; font-weight: 700; letter-spacing: .04em; text-transform: uppercase;
      padding: 2px 8px; border-radius: 10px; white-space: nowrap; }
    .pill-green { background: var(--green-bg); color: var(--green); }
    .pill-red { background: var(--red-bg); color: var(--red); }
    .pill-amber { background: var(--amber-bg); color: var(--amber); }
    .pill-neutral { background: #eeeeee; color: #555; }
    .dot { width: 7px; height: 7px; border-radius: 50%; display: inline-block; flex-shrink: 0; background: #aaa; }
    .dot.green { background: var(--green-bar); } .dot.red { background: var(--red); } .dot.amber { background: #e0a100; }
    .filters { display: flex; gap: 8px; margin-bottom: 12px; flex-wrap: wrap; }
    .filters .search { flex: 1; min-width: 220px; display: flex; align-items: center; gap: 8px; border: 1px solid #cfcfcf;
      border-radius: 4px; padding: 0 10px; background: #fff; }
    .filters .search input { border: 0; flex: 1; padding: 7px 0; }
    .filters .search i { color: #999; }

    /* Dashboard widgets */
    .bars { display: flex; align-items: flex-end; gap: 4px; height: 120px; margin-top: 6px; }
    .bar { flex: 1; min-width: 6px; max-width: 28px; background: var(--green-bar); border-radius: 2px 2px 0 0; }
    .bar.failed { background: var(--red); } .bar.running { background: #e0a100; }
    .bar-axis { display: flex; justify-content: space-between; font-size: .7rem; color: #999; margin-top: 6px; }
    .legend { display: flex; gap: 12px; font-size: .74rem; color: var(--muted); }
    .legend span::before { content: ""; display: inline-block; width: 8px; height: 8px; border-radius: 2px; margin-right: 5px; background: var(--green-bar); }
    .legend span.l-failed::before { background: var(--red); }
    .attn { display: flex; align-items: flex-start; gap: 10px; padding: 9px 0; border-bottom: 1px solid var(--line-soft); }
    .attn:last-child { border-bottom: 0; }
    .attn > i { font-size: 1rem; margin-top: 1px; }
    .attn .a-body { flex: 1; min-width: 0; }
    .attn .a-title { font-weight: 600; color: var(--ink); }
    .attn .a-sub { font-size: .78rem; color: var(--muted); overflow-wrap: anywhere; }
    .list-row { display: flex; justify-content: space-between; gap: 10px; padding: 7px 0; border-bottom: 1px solid var(--line-soft); font-size: .86rem; }
    .list-row:last-child { border-bottom: 0; }
    .dist { margin-bottom: 10px; }
    .dist-head { display: flex; justify-content: space-between; font-size: .82rem; }
    .dist-track { height: 5px; background: #f1f1f1; border-radius: 3px; margin-top: 4px; }
    .dist-fill { height: 100%; background: var(--accent); border-radius: 3px; }

    /* Essentials grids */
    .ess { display: grid; grid-template-columns: repeat(var(--cols, 3), minmax(0, 1fr)); gap: 0 24px; }
    .ess > div { padding: 8px 0; border-bottom: 1px solid var(--line-soft); min-width: 0; }
    .ess dt { font-size: .66rem; font-weight: 700; letter-spacing: .05em; text-transform: uppercase; color: #8a8a8a; }
    .ess dd { margin: 2px 0 0; color: var(--ink); overflow-wrap: anywhere; }
    .band { border-bottom: 1px solid var(--line); margin: 0 -24px 16px; padding: 0 24px 14px; }

    /* Re-provision picker */
    .picker { border: 1px solid var(--line); border-radius: 6px; max-width: 560px; }
    .picker-head { padding: 10px 14px; border-bottom: 1px solid var(--line); font-weight: 600; color: var(--ink);
      display: flex; justify-content: space-between; align-items: center; }
    .picker-body { max-height: 420px; overflow-y: auto; padding: 6px 0; }
    .picker-group { font-size: .68rem; font-weight: 700; letter-spacing: .05em; text-transform: uppercase; color: #999;
      margin: 8px 14px 4px; padding-left: 8px; border-left: 3px solid var(--accent); }
    .picker-row { display: flex; align-items: center; gap: 9px; padding: 5px 14px 5px 24px; cursor: pointer; }
    .picker-row:hover { background: #fffaf0; }
    .picker-row input { accent-color: var(--active-text); }

    /* Dialogs, search palette, notifications */
    dialog.modal { border: 0; border-radius: 8px; padding: 0; width: min(520px, calc(100vw - 32px)); color: var(--text);
      box-shadow: 0 24px 64px rgba(0,0,0,.28); }
    dialog.modal::backdrop { background: rgba(20,20,20,.45); }
    .modal-head { display: flex; justify-content: space-between; align-items: center; padding: 14px 18px; border-bottom: 1px solid var(--line); }
    .modal-body { padding: 16px 18px; }
    .modal-body p:first-child { margin-top: 0; }
    .modal-foot { display: flex; justify-content: flex-end; gap: 8px; padding: 12px 18px; border-top: 1px solid var(--line); background: #fafafa; border-radius: 0 0 8px 8px; }
    .modal .x { background: none; border: 0; font-size: 1.05rem; cursor: pointer; color: #777; padding: 2px 6px; }
    .modal .danger-note { background: var(--red-bg); color: #7a1a10; border-radius: 4px; padding: 9px 11px; font-size: .84rem; }
    .btn-danger { background: var(--red); color: #fff; }
    .btn-danger:hover { background: #a32317; }
    .segmented { display: inline-flex; border: 1px solid #d4d4d4; border-radius: 4px; overflow: hidden; margin-bottom: 12px; }
    .segmented label { padding: 5px 12px; font-size: .82rem; cursor: pointer; }
    .segmented input { display: none; }
    .segmented label:has(input:checked) { background: var(--active-bg); color: var(--active-text); font-weight: 600; }
    .preview-list { max-height: 260px; overflow-y: auto; border: 1px solid var(--line); border-radius: 4px; }
    .preview-list div { display: flex; justify-content: space-between; gap: 10px; padding: 6px 10px; border-bottom: 1px solid var(--line-soft); font-size: .84rem; }
    dialog.modal { overflow: visible; }
    .ac-wrap { position: relative; }
    .ac-list { position: absolute; left: 0; right: 0; top: calc(100% + 4px); background: #fff; border: 1px solid var(--line);
      border-radius: 4px; box-shadow: 0 10px 28px rgba(0,0,0,.14); max-height: 260px; overflow-y: auto; z-index: 5; }
    .ac-item { display: flex; align-items: center; gap: 9px; padding: 7px 10px; cursor: pointer; color: var(--text); font-size: .86rem; }
    .ac-item img { width: 22px; height: 22px; border-radius: 50%; }
    .ac-item i { width: 22px; text-align: center; color: #777; }
    .ac-item .sub { margin-left: auto; color: var(--muted); font-size: .76rem; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; max-width: 55%; }
    .ac-item.sel { background: var(--active-bg); color: var(--active-text); }
    .ac-item.disabled { opacity: .5; cursor: default; }
    .ac-empty { padding: 9px 10px; color: var(--muted); font-size: .82rem; }
    dialog.palette { width: min(600px, calc(100vw - 32px)); margin-top: 12vh; }
    .palette input { width: 100%; border: 0; border-bottom: 1px solid var(--line); border-radius: 8px 8px 0 0; padding: 14px 16px; font-size: .95rem; }
    .palette input:focus { border-color: var(--line); }
    .pal-list { max-height: 360px; overflow-y: auto; padding: 6px 0; }
    .pal-group { font-size: .66rem; font-weight: 700; letter-spacing: .06em; text-transform: uppercase; color: #9a9a9a; padding: 8px 16px 4px; }
    .pal-item { display: flex; align-items: center; gap: 10px; padding: 7px 16px; color: var(--text); font-size: .88rem; }
    .pal-item .sub { margin-left: auto; color: var(--muted); font-size: .78rem; }
    .pal-item.sel, .pal-item:hover { background: var(--active-bg); color: var(--active-text); text-decoration: none; }
    .kbd { font-family: var(--mono); font-size: .66rem; border: 1px solid #5a5a5a; border-radius: 3px; padding: 0 5px; color: #bbb; }
    .bell { position: relative; background: none; border: 0; color: #eee; cursor: pointer; font-size: 1rem; padding: 4px; }
    .bell .count { position: absolute; top: -2px; right: -4px; background: var(--red); color: #fff; font-size: .6rem; font-weight: 700;
      border-radius: 8px; padding: 0 4px; line-height: 14px; min-width: 14px; text-align: center; }
    .notif { position: absolute; top: calc(var(--topbar-h) - 4px); right: 16px; width: 340px; background: #fff; color: var(--text);
      border: 1px solid var(--line); border-radius: 6px; box-shadow: 0 12px 32px rgba(0,0,0,.18); z-index: 120; }
    .notif-head { padding: 10px 14px; border-bottom: 1px solid var(--line); font-weight: 600; color: var(--ink); }
    .notif a { display: flex; gap: 10px; padding: 9px 14px; color: var(--text); border-bottom: 1px solid var(--line-soft); font-size: .84rem; }
    .notif a:hover { background: var(--hover); text-decoration: none; }
    .notif .n-sub { font-size: .76rem; color: var(--muted); }
    .side-badge { margin-left: auto; background: var(--red); color: #fff; font-size: .62rem; font-weight: 700; border-radius: 8px; padding: 0 6px; line-height: 16px; }

    /* Integration detail - layout A: header + horizontal tabs */
    .back { font-size: .82rem; }
    .detail-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 16px; flex-wrap: wrap;
      border-bottom: 1px solid var(--line); margin: 0 -24px; padding: 6px 24px 0; }
    .detail-head h1 { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; font-size: 1.45rem; margin-top: 4px; }
    .detail-sub { font-size: .8rem; color: var(--muted); margin: 2px 0 12px; display: flex; align-items: center; gap: 6px; }
    .tabs { display: flex; gap: 22px; border-bottom: 1px solid var(--line); margin: 0 -24px 18px; padding: 0 24px; overflow-x: auto; }
    .tab { display: inline-flex; align-items: center; gap: 6px; padding: 10px 0 9px; color: #555; font-size: .86rem;
      border-bottom: 2px solid transparent; white-space: nowrap; }
    .tab:hover { color: var(--ink); text-decoration: none; }
    .tab.active { color: var(--ink); font-weight: 600; border-bottom-color: var(--accent); }
    .tab-body { max-width: 960px; }
    .banner { display: flex; align-items: flex-start; gap: 9px; border-radius: 4px; padding: 10px 12px; margin-bottom: 16px; font-size: .86rem; }
    .banner i { margin-top: 1px; }
    .banner.bad { background: var(--red-bg); color: #7a1a10; } .banner.bad i { color: var(--red); }
    .banner.good { background: var(--green-bg); color: #1b4d26; } .banner.good i { color: var(--green-bar); }
    .banner.wait { background: var(--amber-bg); color: #5a4300; } .banner.wait i { color: #c08800; }
    .banner b { font-weight: 700; }
    .form-grid-4 { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px 14px; }
    .form-grid-4 select, .form-grid-4 input { width: 100%; }
    tr.row-link { cursor: pointer; }
    td.chev { width: 24px; color: #b5b5b5; text-align: right; }

    /* Integration detail (legacy list / detail-menu / content) */
    .detail { display: flex; flex: 1; min-width: 0; }
    .d-list { width: 188px; flex-shrink: 0; border-right: 1px solid var(--line); background: #fff;
      position: sticky; top: var(--topbar-h); height: calc(100vh - var(--topbar-h)); overflow-y: auto; }
    .d-list-head { padding: 12px 14px 8px; border-bottom: 1px solid var(--line); }
    .d-list-head h3 { font-size: .88rem; margin-top: 4px; }
    .d-item { display: flex; align-items: center; gap: 8px; padding: 7px 14px; color: var(--text); font-size: .84rem;
      border-bottom: 1px solid var(--line-soft); }
    .d-item:hover { background: var(--hover); text-decoration: none; }
    .d-item.active { background: var(--active-bg); color: var(--active-text); font-weight: 600; }
    .d-item span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .d-menu { width: 150px; flex-shrink: 0; border-right: 1px solid var(--line); background: #fff;
      position: sticky; top: var(--topbar-h); height: calc(100vh - var(--topbar-h)); }
    .d-menu-head { padding: 12px 12px 8px; border-bottom: 1px solid var(--line); }
    .d-menu-head b { display: block; color: var(--ink); font-size: .86rem; overflow-wrap: anywhere; }
    .d-tab { display: flex; align-items: center; gap: 8px; padding: 7px 12px; font-size: .84rem; color: var(--text); border-left: 3px solid transparent; }
    .d-tab i { color: #777; }
    .d-tab:hover { background: var(--hover); text-decoration: none; }
    .d-tab.active { background: var(--active-bg); color: var(--active-text); border-left-color: var(--active-text); font-weight: 600; }
    .d-tab.active i { color: var(--active-text); }
    .d-content { flex: 1; min-width: 0; }
    .d-title { padding: 12px 20px; border-bottom: 1px solid var(--line); display: flex; justify-content: space-between; align-items: flex-end; gap: 12px; flex-wrap: wrap; }
    .crumb { font-size: .76rem; color: var(--muted); }
    .d-title h1 { display: flex; align-items: center; gap: 10px; font-size: 1.35rem; flex-wrap: wrap; }
    .d-body { padding: 16px 20px 40px; }
    .d-body h2 { margin-bottom: 8px; }
    .d-section { margin-top: 20px; }
    .checks .check-row { display: flex; align-items: center; gap: 10px; padding: 7px 0; border-bottom: 1px solid var(--line-soft); }
    .checks .check-row i { font-size: 1rem; }
    .checks .check-row .c-label { flex: 1; color: var(--ink); }
    .checks .check-row .c-value { color: var(--muted); font-size: .82rem; text-align: right; overflow-wrap: anywhere; }
    .ok { color: var(--green-bar); } .bad { color: var(--red); } .warn { color: #e0a100; }
    .codebox { position: relative; background: #f6f6f6; border: 1px solid var(--line); border-radius: 6px; }
    .codebox textarea { width: 100%; border: 0; background: transparent; font-family: var(--mono); font-size: .76rem;
      padding: 12px 14px; resize: vertical; color: #333; }
    .codebox .btn { position: absolute; top: 8px; right: 8px; }

    /* ── Setup / public shell ────────────────────────── */
    .setup-main { max-width: 600px; margin: 0 auto; padding: calc(var(--topbar-h) + 32px) 16px 48px; }
    .setup-main h1 { margin: 6px 0 14px; }
    .setup-main .card { padding: 20px 22px; }
    .setup-main .card p:first-child { margin-top: 0; }
    .setup-main .btn { margin-top: 10px; }
    .docs-list { padding-left: 1.2rem; line-height: 1.8; }
    ol { padding-left: 1.2rem; line-height: 1.7; }
    .org-dropdown { border: 1px solid var(--line); border-radius: 6px; padding: .5rem .9rem; margin: 1rem 0; }
    .org-dropdown summary { cursor: pointer; font-weight: 600; color: var(--ink); }
    .org-dropdown li { padding: .3rem 0; }
    .wizard { display: flex; align-items: center; margin-bottom: 18px; }
    .wizard-step { display: flex; align-items: center; gap: 8px; color: #aaa; }
    .wizard-step .dot { width: 24px; height: 24px; border-radius: 50%; border: 1.5px solid #cfcfcf; background: #fff;
      display: flex; align-items: center; justify-content: center; font-weight: 700; font-size: .76rem; color: #999; }
    .wizard-step .label { font-weight: 600; font-size: .86rem; white-space: nowrap; }
    .wizard-step.done, .wizard-step.active { color: var(--ink); }
    .wizard-step.done .dot { background: var(--ink); border-color: var(--ink); color: #fff; }
    .wizard-step.active .dot { background: var(--accent); border-color: var(--accent); color: #1d1d1d; }
    .wizard-line { flex: 1; height: 1.5px; background: #ddd; margin: 0 10px; min-width: 20px; }
    .wizard-line.done { background: var(--ink); }
    .perm { display: inline-block; font-size: .68rem; font-weight: 700; letter-spacing: .04em; text-transform: uppercase;
      background: #eeeeee; color: #555; border-radius: 3px; padding: 3px 8px; margin: 0 4px 4px 0; }

    /* ── Landing ─────────────────────────────────────── */
    .hero { background: #1f1f1f; color: #e8e8e8; }
    .wrap { max-width: 1040px; margin: 0 auto; padding: 0 24px; }
    .l-nav { display: flex; align-items: center; gap: 22px; height: 64px; }
    .l-nav .brand { font-size: 1.15rem; }
    .l-nav a.navlink { color: #cfcfcf; font-size: .86rem; }
    .l-nav .btn-signin { margin-left: auto; border: 1px solid var(--accent); color: #fff; background: transparent; }
    .l-nav .btn-signin:hover { background: rgba(255,196,81,.12); }
    .hero-grid { display: grid; grid-template-columns: minmax(0, 1.15fr) minmax(0, 1fr); gap: 48px; align-items: center; padding: 56px 0 72px; }
    .kicker { color: var(--accent); font-size: .72rem; font-weight: 700; letter-spacing: .12em; text-transform: uppercase; }
    .hero h1 { color: #fff; font-size: 2.9rem; font-weight: 800; line-height: 1.08; margin: 12px 0 18px; }
    .hero h1 em { font-style: normal; color: var(--accent); }
    .hero p.lead { color: #bdbdbd; font-size: 1.02rem; max-width: 470px; margin: 0 0 24px; }
    .hero .btn-dark { background: transparent; border: 1px solid #666; color: #fff; }
    .hero .btn-dark:hover { background: rgba(255,255,255,.06); }
    .logpanel { background: #161616; border: 1px solid #343434; border-radius: 8px; font-family: var(--mono); font-size: .76rem; }
    .logpanel-head { display: flex; justify-content: space-between; align-items: center; padding: 9px 12px; border-bottom: 1px solid #2e2e2e; color: #aaa; }
    .logpanel-body { padding: 8px 12px 12px; }
    .logline { display: flex; gap: 10px; padding: 3px 0; white-space: nowrap; overflow: hidden; }
    .logline .t { color: #777; } .logline .k { color: var(--accent); } .logline .k.ok { color: #6cc57d; }
    .logline .v { color: #e0e0e0; overflow: hidden; text-overflow: ellipsis; }
    .how { padding: 56px 0; }
    .how h2 { font-size: 1.7rem; margin: 6px 0 24px; }
    .steps { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 16px; }
    .step { border: 1px solid var(--line); border-radius: 6px; padding: 18px; }
    .step-num { font-family: var(--heading-font); color: var(--accent); font-weight: 800; font-size: 1.3rem; display: flex; align-items: center; gap: 8px; }
    .step-num i { color: var(--ink); font-size: 1rem; }
    .step h3 { margin: 10px 0 6px; }
    .step p { margin: 0; color: var(--muted); font-size: .86rem; }
    .l-foot { border-top: 1px solid var(--line); padding: 14px 0; font-size: .8rem; color: var(--muted); }
    .l-foot .wrap { display: flex; justify-content: space-between; }


    /* ── ITL logo, collapsible sidebar, run-status colours ── */
    .brand-logo { width: 24px; height: 24px; border-radius: 5px; display: block; flex-shrink: 0; }
    .side-toggle { display: flex; align-items: center; gap: 10px; width: calc(100% - 24px); margin: 0 12px 6px; padding: 6px 8px;
      background: transparent; border: 1px solid var(--line); border-radius: 4px; color: #666; font: inherit; font-size: .8rem; cursor: pointer; }
    .side-toggle:hover { background: var(--hover); }
    .side-toggle i { width: 16px; text-align: center; }
    html.side-min .sidebar { width: 56px; overflow-x: hidden; }
    html.side-min .side-link { justify-content: center; padding: 9px 0; }
    html.side-min .side-link span, html.side-min .side-label, html.side-min .side-toggle span { display: none; }
    html.side-min .side-toggle { width: 36px; margin: 0 10px 6px; justify-content: center; padding: 6px 0; }
    html.side-min .side-badge { display: none; }
    .bar.running { background: #f2b705; }
    .bar.slow { background: #e8710a; }
    .bar.stalled { background: var(--info-blue); }
    .legend { flex-wrap: wrap; }
    .legend span.l-running::before { background: #f2b705; } .legend span.l-slow::before { background: #e8710a; }
    .legend span.l-stalled::before { background: var(--info-blue); }
    .pill-orange { background: #fff0e0; color: #a14f00; } .pill-blue { background: #eaf1ff; color: #1d4ed8; }

    @media (max-width: 1000px) {
      .tiles { grid-template-columns: repeat(2, minmax(0, 1fr)); }
      .grid-2, .hero-grid, .steps { grid-template-columns: minmax(0, 1fr); }
      .form-grid-4 { grid-template-columns: repeat(2, minmax(0, 1fr)); }
      .ess { --cols: 2 !important; }
      .d-list { width: 150px; }
      .d-menu { width: 128px; }
      .top-search { display: none; }
    }
    @media (max-width: 720px) {
      .sidebar { width: 52px; } .side-link span, .side-label { display: none; } .side-toggle { display: none; }
      .d-list { display: none; }
      .form-grid, .form-grid-4 { grid-template-columns: minmax(0, 1fr); }
      .org-chip { display: none; }
    }
  </style>"""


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


_NAV = [
    ("dashboard", "/manage", "Dashboard", "bi-grid-1x2"),
    ("overview", "/manage/overview", "Overview", "bi-speedometer2"),
    ("integrations", "/manage/integrations", "Integrations", "bi-diagram-3"),
    ("packages", "/manage/packages", "Packages", "bi-box-seam"),
    ("reprovision", "/manage/reprovision", "Re-provision", "bi-arrow-repeat"),
    ("activity", "/manage/activity", "Activity", "bi-clock-history"),
    ("webhooks", "/manage/webhooks", "Webhook deliveries", "bi-broadcast"),
]
_NAV_SETTINGS = [
    ("managers", "/manage/managers", "Managers", "bi-people"),
    ("audit", "/manage/audit", "Audit log", "bi-journal-text"),
    ("configuration", "/manage/configuration", "Configuration", "bi-sliders"),
]
_MANAGE_ROUTES = {href: key for key, href, _label, _icon in _NAV + _NAV_SETTINGS}


def _attention_items(cis: list) -> list:
    """What needs a human: failed or pending integrations, pending deletions, and orgs the
    App isn't installed on. Shared by the dashboard's "Needs attention" card and the
    notifications bell, so both always agree."""
    items = []
    for ci in sorted(cis, key=lambda c: c["name"]):
        if ci.get("deleteRequested"):
            items.append({"icon": "bi-trash3 warn", "title": ci["name"], "sub": "Deletion pending - access is revoked on the next reconcile",
                          "href": _account_url(ci["namespace"], ci["name"]), "action": "View"})
        elif ci["phase"] == "Failed":
            items.append({"icon": "bi-x-circle bad", "title": ci["name"], "sub": (ci["message"] or "reconcile failed")[:140],
                          "href": _account_url(ci["namespace"], ci["name"], "diagnose"), "action": "Diagnose"})
        elif ci["phase"] != "Ready":
            items.append({"icon": "bi-hourglass-split warn", "title": ci["name"], "sub": "Pending first reconcile",
                          "href": _account_url(ci["namespace"], ci["name"]), "action": "View"})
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
    items += [{"group": "Pages", "label": label, "sub": "", "icon": icon, "href": href}
              for _key, href, label, icon in _NAV + _NAV_SETTINGS]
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
        f'<span class="avatar">{html.escape(_initials(identity))}</span><span>{html.escape(identity)}</span>'
        if identity else ""
    )
    return f"""
<header class="topbar">
  <a class="brand" href="/manage"><img class="brand-logo" src="/pwa-icon-192.png" alt="" width="24" height="24">{html.escape(MANIFEST_NAME)}</a>
  <span class="org-chip" title="{html.escape(', '.join(orgs))}"><i class="bi bi-building"></i>{html.escape(org_label)}</span>
  <form class="top-search" method="get" action="/manage/integrations">
    <i class="bi bi-search"></i>
    <input type="text" name="q" id="topSearch" value="{html.escape(search)}" placeholder="Search integrations, repos, pages" autocomplete="off">
    <span class="kbd">Ctrl K</span>
  </form>
  <div class="top-right">
    {'<button class="bell" type="button" id="bellBtn" title="Notifications"><i class="bi bi-bell"></i><span class="count" id="bellCount" hidden></span></button>' if identity else ''}
    {user_html}
  </div>
</header>"""


def _sidebar_html(active: str) -> str:
    def link(key, href, label, icon):
        cls = "side-link active" if key == active else "side-link"
        return f'<a class="{cls}" href="{href}" title="{label}"><i class="bi {icon}"></i><span>{label}</span></a>'
    # Only shown for a build that set a version, so a local run renders the same as before.
    build = version_label()
    build_html = (
        f'<div class="side-label" style="margin-top:auto;text-transform:none;opacity:.7">{html.escape(build)}</div>'
        if build else ""
    )
    return (
        '<nav class="sidebar" aria-label="Main">'
        '<button class="side-toggle" type="button" id="sideToggle" aria-pressed="false" aria-label="Collapse sidebar" title="Collapse sidebar">'
        '<i class="bi bi-chevron-bar-left"></i><span>Collapse</span></button>'
        + "".join(link(*item) for item in _NAV)
        + '<div class="side-label">Settings</div>'
        + "".join(link(*item) for item in _NAV_SETTINGS)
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


def _doc(title: str, body: str) -> str:
    return f"""<!doctype html>
<html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)} · {html.escape(MANIFEST_NAME)}</title>
<link rel="icon" type="image/png" href="/favicon.png">
<link rel="manifest" href="/manifest.webmanifest">
<link rel="apple-touch-icon" href="/pwa-icon-192.png">
<meta name="theme-color" content="{PWA_THEME_COLOR}">
{_PAGE_STYLE}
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
<dialog class="modal palette" id="palette">
  <input type="text" id="palQ" placeholder="Search integrations, pages and actions" autocomplete="off">
  <div class="pal-list" id="palList"></div>
</dialog>
<div class="notif" id="notifPanel" hidden><div class="notif-head">Notifications</div><div id="notifList"><div class="notif-head muted small" style="font-weight:400;">Loading&hellip;</div></div></div>
<script>
(function () {
  document.addEventListener("click", function (e) {
    var o = e.target.closest("[data-open]");
    if (o) { e.preventDefault(); document.getElementById(o.dataset.open).showModal(); }
    var c = e.target.closest("[data-close]");
    if (c) { e.preventDefault(); c.closest("dialog").close(); }
  });
  document.querySelectorAll("dialog.modal").forEach(function (d) {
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
        (it.sub ? '<span class="sub">' + esc(it.sub) + "</span>" : "") + "</a>";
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
        return '<a href="' + n.href + '"><i class="bi ' + n.icon + '"></i><div><div>' + esc(n.title) + '</div><div class="n-sub">' + esc(n.sub) + "</div></div></a>";
      }).join("") : '<div class="notif-head muted small" style="font-weight:400;">Nothing needs attention.</div>';
    });
    bell.addEventListener("click", function (e) { e.stopPropagation(); panel.hidden = !panel.hidden; });
    document.addEventListener("click", function (e) { if (!panel.hidden && !panel.contains(e.target)) panel.hidden = true; });
  }
})();
</script>"""


def _app_page(title: str, active: str, identity: str, body_html: str, flash: str = "", search: str = "") -> str:
    """Authenticated portal shell: top bar + sidebar + content."""
    return _doc(title, f"""
{_topbar_html(identity, search)}
<div class="layout">
{_sidebar_html(active)}
<main class="content">{_flash_html(flash)}{body_html}</main>
</div>
{_SHELL_JS}""")


def _page(title: str, body_html: str, wide: bool = False) -> str:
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
</script>""")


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



