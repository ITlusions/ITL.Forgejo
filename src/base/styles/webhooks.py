"""Stylesheet for the 'webhooks' area (design: Webhook-deliveries)."""

from .registry import register

CSS = """
    .hook-table td.act { text-align: right; }
    .hook-table td.act form { display: inline-flex; margin: 0; }
    .hook-table td.hook-subject { overflow-wrap: anywhere; }
"""

register("webhooks", CSS, pages=("webhooks",))
