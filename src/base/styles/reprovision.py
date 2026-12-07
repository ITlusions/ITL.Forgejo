"""Stylesheet for the 'reprovision' area (design: Re-provision, Flyout-Re-provision)."""

from .registry import register

CSS = """
    .rp-note { margin: 0 0 14px; max-width: 720px; }
    .rp-picker { display: flex; flex-direction: column; gap: 14px; }
    .rp-row.off { cursor: not-allowed; opacity: .6; }
    .rp-form { max-width: 880px; display: flex; flex-direction: column; gap: 14px; }
    .rp-bar { display: flex; align-items: center; gap: 14px; flex-wrap: wrap; }
    .rp-group { padding: 12px 16px; }
    .rp-group + .rp-group { margin-top: 0; }
    .rp-group > h3 { font-size: .86rem; margin-bottom: 4px; }
    .rp-list { display: flex; flex-direction: column; }
    .rp-row { display: flex; align-items: flex-start; gap: 10px; padding: 9px 0; border-bottom: 1px solid var(--line-soft); cursor: pointer; overflow-wrap: anywhere; }
    .rp-row:last-child { border-bottom: 0; }
    .rp-row input { margin-top: 2px; flex: none; }
    .rp-row:hover span { color: var(--ink); }
    .rp-form .preview-list div { align-items: center; }
"""

register("reprovision", CSS, pages=("reprovision",))
