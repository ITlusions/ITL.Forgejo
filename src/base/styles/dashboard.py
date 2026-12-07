"""Stylesheet for the 'dashboard' area. Add rules to CSS; they load after the shared layer (see base.styles)."""

from .registry import register

# Bar colours (succeeded green, failed red, running yellow, slow orange, stalled blue) stay defined in the
# shared layer next to the legend; only the chart frame is restyled here. The chart card (.dash-runs) is also
# used on the Overview monitoring tab, so these rules are registered for both pages below.
CSS = """
    .dash-grid { margin-top: 14px; }
    .dash-tiles { margin-top: 14px; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr)); }
    .dash-tiles .tile-label { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
    .dash-tiles .tile-label .more { font-size: .75rem; font-weight: 400; letter-spacing: 0; text-transform: none; }
    .dash-runs .card-title { align-items: flex-start; flex-wrap: wrap; }
    .dash-runs .legend { margin-bottom: 4px; }
    .dash-runs .bars { height: 140px; padding: 8px 8px 0; background: var(--canvas); border: 1px solid var(--line-soft);
      border-radius: var(--radius-sm); margin-top: 10px; }
    .dash-runs .bar { max-width: 22px; }
    .dash-runs .bar-axis { padding: 0 2px; }
    .dash-runs .legend { font-size: .75rem; }
    .dash-stack { display: flex; flex-direction: column; gap: 14px; min-width: 0; }
    .dash-stack > .card { margin-top: 0; }
    .dash-recent { display: flex; align-items: center; gap: 10px; padding: 8px 0; border-bottom: 1px solid var(--line-soft); }
    .dash-recent:last-child { border-bottom: 0; }
    .dash-recent .dr-main { flex: 1; min-width: 0; display: flex; flex-direction: column; }
    .dash-recent .dr-name { font-weight: 600; overflow-wrap: anywhere; }
    .dash-recent .dr-sub { font-size: .78rem; color: var(--muted); overflow-wrap: anywhere; }
    .dash-quick { display: flex; align-items: center; gap: 10px; padding: 9px 0; border-bottom: 1px solid var(--line-soft); }
    .dash-quick:last-child { border-bottom: 0; }
    .dash-quick i { color: var(--link); }
    @media (max-width: 640px) { .dash-tiles { grid-template-columns: minmax(0, 1fr); } }
"""

register("dashboard", CSS, pages=("dashboard", "overview"))
