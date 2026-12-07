"""Stylesheet for the 'integrations' area. Add rules to CSS; they load after the shared layer (see base.styles)."""

from .registry import register

CSS = """
    .int-search { flex: 1; min-width: 220px; display: flex; align-items: center; gap: 8px; border: 1px solid var(--line);
      border-radius: var(--radius-sm); background: var(--surface); padding: 0 10px; height: var(--control-h); }
    .int-search input { border: 0; flex: 1; height: 100%; padding: 0; outline: 0; min-width: 0; background: transparent; }
    .int-search:focus-within { outline: 2px solid var(--focus); }
    .int-search i { color: var(--muted); }
    .int-meta { font-size: .82rem; margin-bottom: 8px; }
    #ciTable td.chev { text-align: right; color: var(--muted); width: 32px; }
    #ciTable tr.row-link:hover td { background: var(--hover); }
"""

register("integrations", CSS, pages=("integrations",))