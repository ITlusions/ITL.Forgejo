"""Stylesheet for the 'managers' area (design: Access-control-IAM, Flyout-Add-manager)."""

from .registry import register

CSS = """
    .mgr-note { margin: 0 0 14px; max-width: 720px; }
    .mgr-table td.act { text-align: right; }
    .mgr-table td.act form, .cmd form { display: inline-flex; margin: 0; }
    .mgr-table td code { overflow-wrap: anywhere; }
    .mgr-h { font-size: .95rem; margin: 0 0 8px; }
    .mgr-foot { margin: 10px 0 6px; }
    .mgr-team { margin-top: 12px; }
    .mgr-picked { margin: 0; }
    .mgr-picked:empty { display: none; }
    .flyout .ac-wrap input { width: 100%; }
    .flyout .segmented { margin-bottom: 0; align-self: flex-start; }
"""

register("managers", CSS, pages=("managers",))
