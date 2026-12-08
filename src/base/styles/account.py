"""Stylesheet for the 'account' area. Add rules to CSS; they load after the shared layer (see base.styles)."""

from .registry import register

CSS = """
    .tab-body { margin-top: 16px; }
    .tab-body .card { margin-bottom: 16px; }
    .acc-lead { margin: 0 0 12px; }
    .acc-note { margin-top: 12px; }
    .acc-checks { margin: 14px 0; }
    .cfg-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px 20px; }
    .cfg-grid .wide { grid-column: 1 / -1; }
    .cfg-grid input[type=text], .cfg-grid select, .cfg-grid textarea { width: 100%; }
    .cfg-help { font-weight: 400; color: var(--muted); font-size: .76rem; }
    .cfg-fixed { opacity: .85; }
    @media (max-width: 720px) { .cfg-grid { grid-template-columns: minmax(0, 1fr); } }
    .acc-msg { margin: 0; white-space: pre-wrap; overflow-wrap: anywhere; }
    .acc-ess { margin: 0; }
    .acc-repos { margin-bottom: 16px; }
    .acc-confirm { margin-top: 12px; }
    .acc-confirm b { color: var(--ink); }
    .acc-json { margin: 0; max-height: 50vh; overflow: auto; background: var(--canvas); border: 1px solid var(--line);
      border-radius: var(--radius-sm); padding: 10px 12px; font-size: .78rem; white-space: pre; }
    .acc-gotcha { background: var(--amber-bg); border: 1px solid var(--amber-line); border-radius: var(--radius);
      padding: .6rem .8rem; color: #5a4300; }
    .acc-copywrap { position: relative; }
    .acc-code { width: 100%; font-family: ui-monospace, Consolas, monospace; font-size: .75rem; }
    .acc-copy { position: absolute; top: .5rem; right: .5rem; }
    .checks { max-width: 760px; }
    @media (max-width: 640px) {
      .acc-ess { --cols: 1 !important; }
    }
    .acc-failure { align-items: center; }
    .acc-failure > div { flex: 1; overflow-wrap: anywhere; }
    .acc-checklist, .acc-fixes { max-width: 760px; }
    .acc-inline-field { min-width: 240px; }
    .acc-iam td.act { text-align: right; width: 1%; white-space: nowrap; }
    .acc-props th { width: 220px; }
    .acc-activity td:first-child { white-space: nowrap; }
    .sidebar .side-back { font-weight: 600; }
    @media (max-width: 640px) {
      .acc-fail thead { display: none; }
      .acc-fail, .acc-fail tbody, .acc-fail tr, .acc-fail td { display: block; width: 100%; }
      .acc-fail tr { padding: 8px 12px; border-bottom: 1px solid var(--line); }
      .acc-fail td { border: 0; padding: 2px 0; }
      .acc-fail td[data-label]::before { content: attr(data-label) " "; color: var(--muted); font-size: .76rem; }
    }
"""

register("account", CSS, pages=())