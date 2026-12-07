"""SVG structure diagram of one workflow for the Pipelines pages, in the style of the package diagrams:
the workflow on the left, one box per ``uses:`` reference on the right, an arrow per reference labelled
with the job that makes it. The box colour is the ref status."""

import html

from base.services.package_diagrams import _svg_esc
from base.services.pipeline_parsers import short_ref

_FILL = {"Current": "var(--green-bg)", "Pinned": "var(--green-bg)", "Outdated": "var(--amber-bg)",
         "Floating": "var(--red-bg)", "Unresolved": "var(--red-bg)", "Unknown": "var(--surface)"}


def workflow_diagram_svg(workflow: dict) -> str:
    """workflow: a parsed workflow with ``refs`` (see pipelines.build_pipeline_data)."""
    refs = [r for r in workflow.get("refs", []) if r["kind"] != "local"] or []
    row_h, top = 58, 14
    height = max(100, top * 2 + row_h * max(len(refs), 1))
    cy = height // 2
    title = workflow["name"]
    subtitle = ", ".join(workflow["on"]) or "no trigger"
    parts = [
        (f'<svg viewBox="0 0 700 {height}" role="img" aria-label="Structure of {html.escape(title)}" '
         f'style="width:100%;max-width:700px;height:auto;color:var(--ink);font-family:var(--font);">'
         '<defs><marker id="wf-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto">'
         '<path d="M0 0L10 5L0 10z" fill="currentColor"/></marker></defs>'),
        (f'<rect x="10" y="{cy - 30}" width="190" height="60" rx="6" fill="var(--amber-bg)" stroke="currentColor"/>'
         f'<text x="105" y="{cy - 6}" text-anchor="middle" font-size="13" font-weight="700" fill="currentColor">{_svg_esc(title, 24)}</text>'
         f'<text x="105" y="{cy + 12}" text-anchor="middle" font-size="10.5" fill="currentColor">{_svg_esc(subtitle, 30)}</text>'),
    ]
    for i, ref in enumerate(refs):
        y = top + i * row_h + row_h // 2
        label_x, label_y = 290, (cy + y) // 2 - 4
        parts.append(f'<path d="M200 {cy} C 280 {cy}, 300 {y}, 380 {y}" fill="none" stroke="currentColor" stroke-width="1.4" marker-end="url(#wf-arrow)"/>')
        # the halo keeps the label readable where several arrows cross
        parts.append(f'<text x="{label_x}" y="{label_y}" text-anchor="middle" font-size="10" fill="currentColor" '
                     f'stroke="var(--surface)" stroke-width="3" paint-order="stroke">{_svg_esc(ref["job"], 18)}</text>')
        name = ref["repo"] + (("/" + ref["path"]) if ref["path"] else "")
        detail = f'@{short_ref(ref)} · {ref["status"]}'
        parts.append(f'<rect x="382" y="{y - 24}" width="300" height="48" rx="6" fill="{_FILL.get(ref["status"], "var(--surface)")}" stroke="currentColor"/>'
                     f'<text x="394" y="{y - 4}" font-size="12.5" font-weight="700" fill="currentColor">{_svg_esc(name, 36)}</text>'
                     f'<text x="394" y="{y + 13}" font-size="10.5" fill="currentColor">{_svg_esc(detail, 48)}</text>')
    if not refs:
        parts.append(f'<text x="390" y="{cy + 4}" font-size="12" fill="currentColor">runs its own steps, no external references</text>')
    parts.append("</svg>")
    return "".join(parts)
