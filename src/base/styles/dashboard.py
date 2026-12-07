"""Stylesheet for the 'dashboard' area. Add rules to CSS; they load after the shared layer (see base.styles)."""

from .registry import register

# Bar colours (succeeded green, failed red, running yellow, slow orange, stalled blue) stay defined in the
# shared layer next to the legend; only the chart frame is restyled here.
CSS = """
    .dash-grid { margin-top: 14px; }
    .dash-runs .card-title { align-items: flex-start; flex-wrap: wrap; }
    .dash-runs .bars { height: 140px; padding: 8px 8px 0; background: var(--canvas); border: 1px solid var(--line-soft);
      border-radius: var(--radius-sm); margin-top: 10px; }
    .dash-runs .bar { max-width: 22px; }
    .dash-runs .bar-axis { padding: 0 2px; }
    .dash-runs .legend { font-size: .75rem; }
"""

register("dashboard", CSS, pages=("dashboard",))
