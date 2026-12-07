"""Stylesheet for the 'activity' area. Add rules to CSS; they load after the shared layer (see base.styles).

Design: Activity-log. Run colours follow the Dashboard bars (green, red, yellow, orange slow, blue stalled).
"""

from .registry import register

CSS = """
    .run-filters { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 14px; }
    .run-filters .chip { color: var(--text); }
    .run-filters .chip:hover { background: var(--hover); text-decoration: none; }
    .run-filters .chip .n { color: var(--muted); font-weight: 600; }
    .run-filters .chip.on { background: var(--ink); border-color: var(--ink); color: #fff; }
    .run-filters .chip.on .n { color: var(--accent); }
    .run-filter-label { align-self: center; font-size: .78rem; color: var(--muted); padding-right: 2px; }
    .run-count { font-size: .78rem; color: var(--muted); padding: 0 8px; }
    .cbtn[disabled] { opacity: .5; cursor: not-allowed; }
    .cbtn[disabled]:hover { background: transparent; }
    .cmd form, form.inline-act { display: inline-flex; margin: 0; }
    .run-table th.sel, .run-table td.sel { width: 36px; padding-right: 0; }
    .run-table td.act { text-align: right; }
    .run-table td.run-name code { overflow-wrap: anywhere; }
    .run-note { font-size: .78rem; color: var(--muted); }
    .run-legend { margin: 12px 0 6px; }
    .run-log { margin-top: 16px; }
    .run-log .logpanel-body { max-height: 60vh; overflow: auto; white-space: pre-wrap; overflow-wrap: anywhere; }
    @media (max-width: 720px) {
      .run-table td, .run-table th { padding-left: 8px; padding-right: 8px; }
    }
"""

register("activity", CSS, pages=("activity",))
