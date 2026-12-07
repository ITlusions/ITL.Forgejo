"""Stylesheet for the 'identity' area (Identity). Add rules to CSS; they load after the shared layer (see base.styles)."""

from .registry import register

CSS = """
.id-filter .id-chip { text-decoration: none; color: var(--text); }
.id-filter .id-chip.on { background: var(--active-bg); border-color: var(--active-bar); color: var(--active-text); font-weight: 700; }
.id-table code, .id-matrix code { overflow-wrap: anywhere; }
.id-matrix th[scope=row] { font-weight: 600; text-align: left; }
.id-cell { display: inline-flex; align-items: center; gap: 4px; padding: 2px 8px; border-radius: 12px; font-size: .8rem;
  text-decoration: none; background: var(--green-bg); color: var(--green); border: 1px solid var(--line); }
.id-cell.read { background: var(--blue-bg); color: var(--info-blue); }
.id-pre { margin: 0 0 10px; padding: 10px 12px; background: var(--canvas); border: 1px solid var(--line);
  border-radius: var(--radius-sm); font-family: var(--mono); font-size: .78rem; white-space: pre; overflow: auto; }
.id-fs { border: 1px solid var(--line); border-radius: var(--radius-sm); margin: 0 0 12px; padding: 8px 12px 12px; }
.id-fs legend { font-size: .78rem; font-weight: 700; padding: 0 4px; }
.id-off { opacity: .6; }
.id-why { display: block; font-size: .76rem; color: var(--muted); font-weight: 400; }
.id-ack { margin-top: 8px; }
.id-fields { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px 16px; margin-bottom: 12px; }
.id-test { margin-bottom: 14px; }
.id-result { margin-top: 14px; }
.id-result .banner { margin: 12px 0 0; }

/* Phone: the tables become one card per row, labelled by the data-label of each cell. */
@media (max-width: 720px) {
  .id-fields { grid-template-columns: minmax(0, 1fr); }
  .id-table thead, .id-matrix thead { position: absolute; left: -9999px; }
  .id-table, .id-table tbody, .id-table tr, .id-table td,
  .id-matrix, .id-matrix tbody, .id-matrix tr, .id-matrix td, .id-matrix th { display: block; width: 100%; }
  .id-table tr, .id-matrix tr { border: 1px solid var(--line); border-radius: var(--radius); margin-bottom: 10px; padding: 6px 10px; background: var(--surface); }
  .id-table td, .id-matrix td { display: flex; gap: 10px; border: 0; padding: 4px 0; }
  .id-table td::before, .id-matrix td::before { content: attr(data-label); flex: none; width: 76px; color: var(--muted); font-size: .76rem; }
}
"""

register("identity", CSS, pages=("identity",))
