"""Stylesheet for the 'runners' area (Runners). Add rules to CSS; they load after the shared layer (see base.styles)."""

from .registry import register

CSS = """
.run-tiles { grid-template-columns: repeat(5, minmax(0, 1fr)); margin-bottom: 16px; }
.run-filters label { display: inline-flex; align-items: center; gap: 6px; font-size: .82rem; font-weight: 600; }
.run-forgejo { border-style: dashed; }
.run-note { margin-top: 12px; max-width: 80ch; }
.run-cards { display: none; }
.run-card { display: block; background: var(--surface); border: 1px solid var(--line); border-radius: var(--radius);
  padding: 12px 14px; margin-bottom: 10px; color: inherit; text-decoration: none; }
.run-card .rc-top { display: flex; justify-content: space-between; align-items: center; gap: 8px; margin-bottom: 4px; }
.run-log, .run-code { background: #1f2328; color: #e6edf3; border-radius: var(--radius); padding: 12px 14px; overflow: auto;
  font-size: .78rem; line-height: 1.5; max-height: 480px; white-space: pre; margin: 8px 0 16px; }
.run-wizard { display: flex; flex-direction: column; gap: 14px; max-width: 860px; }
.run-wizard h3 { margin: 10px 0 0; font-size: .95rem; }
.run-wizard .field-err { color: var(--red); font-weight: 600; }
.run-wizard label.check { flex-direction: row; align-items: center; gap: 8px; font-weight: 400; }
.wiz-nav { display: flex; gap: 8px; flex-wrap: wrap; margin-top: 8px; }
.wiz-nav .wiz-prev { order: -1; }
@media (max-width: 900px) { .run-tiles { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
@media (max-width: 720px) {
  .run-table { display: none; }
  .run-cards { display: block; }
}
"""

register("runners", CSS, pages=("runners",))
