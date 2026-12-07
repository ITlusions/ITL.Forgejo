"""Stylesheet for the 'diagnose' area (Diagnose and solve problems). Add rules to CSS; they load after the shared layer (see base.styles)."""

from .registry import register

CSS = """
    .dg-card h2 { margin-bottom: 8px; }
    .dg-list { list-style: none; margin: 0; padding: 0; }
    .dg-row { display: flex; align-items: center; gap: 12px; padding: 10px 0; border-top: 1px solid var(--line-soft); }
    .dg-row:first-child { border-top: 0; }
    .dg-t { flex: 1; min-width: 0; }
    .dg-title { font-weight: 600; color: var(--ink); overflow-wrap: anywhere; }
    .dg-detail { font-size: .84rem; color: var(--muted); overflow-wrap: anywhere; }
    .dg-ic { font-size: 1.05rem; }
    .dg-ic.bad { color: var(--red); } .dg-ic.warn { color: var(--amber); }
    .dg-checked, .dg-note { margin: 8px 0; }
"""

register("diagnose", CSS, pages=("diagnose",))
