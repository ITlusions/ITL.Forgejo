"""Stylesheet for the 'overview' area. Add rules to CSS; they load after the shared layer (see base.styles)."""

from .registry import register

CSS = """
    /* The tab row on this page scrolls to anchored sections, so leave room for the sticky top bar. */
    .ov-section { scroll-margin-top: calc(var(--topbar-h) + 12px); }
    .ov-inline { margin: 0; }
    .ov-grid { align-items: start; }
    .ov-grid > .card { margin-top: 0; }
    .ov-line { margin: 0 0 8px; display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
    .ov-install { margin-top: 10px; }
    .ov-tiles { margin: 14px 0; }
    details.essentials { margin-bottom: 14px; }
    .ov-section > .muted.small { margin: 8px 0 14px; }
    #properties.ov-section { margin-bottom: 0; }
    #properties .ess > div:nth-last-child(-n+2) { border-bottom: 0; }
    @media (max-width: 1000px) { #properties .ess > div:nth-last-child(-n+2) { border-bottom: 1px solid var(--line-soft); } }
    .ov-grid .card + .card { margin-top: 0; }
    /* Title-bar buttons wrap instead of overflowing on a phone. */
    .titlebar .ta { flex-wrap: wrap; }
"""

register("overview", CSS, pages=("overview",))
