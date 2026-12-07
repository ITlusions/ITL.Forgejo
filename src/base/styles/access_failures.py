"""Stylesheet for the 'access_failures' area (Access failures). Add rules to CSS; they load after the shared layer (see base.styles)."""

from .registry import register

CSS = """
.af-enable { max-width: 60ch; margin: 8px auto 0; font-size: 13px; color: var(--muted, #605e5c); }
.af-table td { vertical-align: top; }
"""

register("access_failures", CSS, pages=("access_failures",))