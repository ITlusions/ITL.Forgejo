"""Stylesheet for the 'configuration' area (design: Configuration)."""

from .registry import register

CSS = """
    .cfg-note { margin: 0 0 14px; max-width: 720px; }
    .cfg-table td { overflow-wrap: anywhere; }
"""

register("configuration", CSS, pages=("configuration",))
