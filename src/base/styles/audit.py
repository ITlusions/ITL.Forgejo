"""Stylesheet for the 'audit' area (design: Audit-log)."""

from .registry import register

CSS = """
    .audit-table td.audit-action { font-weight: 600; color: var(--ink); }
    .audit-table td.audit-target { overflow-wrap: anywhere; }
"""

register("audit", CSS, pages=("audit",))
