"""Stylesheet for the 'github_app' area (GitHub App). Add rules to CSS; they load after the shared layer (see base.styles)."""

from .registry import register

CSS = """
    .ga-warn { padding: 0; overflow: hidden; margin-top: 16px; }
    .ga-orgs { margin-top: 16px; }
    .ga-orgs h2 { margin-bottom: 8px; }
    .ga-links ul { margin: 6px 0 0; padding-left: 18px; }
    .ga-json { margin: 8px 0 0; padding: 12px; max-height: 60vh; overflow: auto; background: #f6f6f6; border: 1px solid var(--line);
               border-radius: var(--radius-sm); font-family: var(--mono); font-size: .78rem; white-space: pre; }
"""

register("github_app", CSS, pages=("github_app",))
