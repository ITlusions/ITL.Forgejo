"""Stylesheet for the 'forgejo_status' area (Forgejo). Add rules to CSS; they load after the shared layer (see base.styles)."""

from .registry import register

CSS = """
    .fg-card { padding-bottom: 8px; }
    .fg-card h2 { margin-bottom: 4px; }
    .fg-checks .check-detail { overflow-wrap: anywhere; }
    .fg-when { margin: 10px 0 4px; }
"""

register("forgejo_status", CSS, pages=("forgejo",))
