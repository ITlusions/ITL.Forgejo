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
    #properties.ov-section { margin-bottom: 0; }
    #properties .ess > div:nth-last-child(-n+4) { border-bottom: 0; }
    @media (max-width: 1000px) { #properties .ess > div:nth-last-child(-n+4) { border-bottom: 1px solid var(--line-soft); } }
"""

register("overview", CSS, pages=("overview",))
