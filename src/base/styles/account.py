"""Stylesheet for the 'account' area. Add rules to CSS; they load after the shared layer (see base.styles)."""

from .registry import register

CSS = """
    .tab-body { margin-top: 16px; }
    .tab-body .card { margin-bottom: 16px; }
    .acc-lead { margin: 0 0 12px; }
    .acc-note { margin-top: 12px; }
    .acc-checks { margin: 14px 0; }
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
"""

register("account", CSS, pages=())