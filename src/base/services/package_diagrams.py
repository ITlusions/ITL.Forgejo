"""SVG diagrams for the package detail pages, returned as strings (templates embed them with |safe)."""

import html


def _svg_esc(text: str, limit: int = 34) -> str:
    text = text if len(text) <= limit else text[:limit - 1] + "…"
    return html.escape(text)


def dependency_diagram_svg(title: str, subtitle: str, deps: list) -> str:
    """deps: [(name, detail, tag)] - the package on the left, one box per dependency on the right,
    an arrow for each labelled with the version constraint."""
    row_h, top = 54, 14
    height = max(100, top * 2 + row_h * max(len(deps), 1))
    cy = height // 2
    parts = [
        (f'<svg viewBox="0 0 700 {height}" role="img" aria-label="Dependency diagram for {html.escape(title)}" '
         f'style="width:100%;max-width:700px;height:auto;color:var(--ink);font-family:var(--font);">'
         '<defs><marker id="dep-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto">'
         '<path d="M0 0L10 5L0 10z" fill="currentColor"/></marker></defs>'),
        (f'<rect x="10" y="{cy - 28}" width="190" height="56" rx="6" fill="var(--amber-bg)" stroke="currentColor"/>'
         f'<text x="105" y="{cy - 4}" text-anchor="middle" font-size="13" font-weight="700" fill="currentColor">{_svg_esc(title, 24)}</text>'
         f'<text x="105" y="{cy + 14}" text-anchor="middle" font-size="11" fill="currentColor">{_svg_esc(subtitle, 26)}</text>'),
    ]
    for i, (name, detail, tag) in enumerate(deps):
        y = top + i * row_h + row_h // 2
        parts.append(f'<path d="M200 {cy} C 280 {cy}, 300 {y}, 380 {y}" fill="none" stroke="currentColor" stroke-width="1.4" marker-end="url(#dep-arrow)"/>')
        if tag:
            parts.append(f'<text x="290" y="{(cy + y) // 2 - 4}" text-anchor="middle" font-size="10" fill="currentColor">{_svg_esc(tag, 18)}</text>')
        parts.append(f'<rect x="382" y="{y - 22}" width="300" height="44" rx="6" fill="var(--surface)" stroke="currentColor"/>'
                     f'<text x="394" y="{y - 3}" font-size="12.5" font-weight="700" fill="currentColor">{_svg_esc(name, 36)}</text>'
                     f'<text x="394" y="{y + 13}" font-size="10.5" fill="currentColor">{_svg_esc(detail, 44)}</text>')
    if not deps:
        parts.append(f'<text x="390" y="{cy + 4}" font-size="12" fill="currentColor">no dependencies</text>')
    parts.append("</svg>")
    return "".join(parts)


def dockerfile_diagram_svg(stages: list) -> str:
    """Stages stacked top to bottom, each with its base image on the left; COPY --from edges
    between stages run along the right-hand side."""
    row_h = 74
    height = max(90, 20 + row_h * len(stages))
    right = 560
    ys = {}
    parts = [(f'<svg viewBox="0 0 700 {height}" role="img" aria-label="Dockerfile build stages" '
              f'style="width:100%;max-width:700px;height:auto;color:var(--ink);font-family:var(--font);">'
              '<defs><marker id="df-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto">'
              '<path d="M0 0L10 5L0 10z" fill="currentColor"/></marker></defs>')]
    for st in stages:
        y = 14 + st["index"] * row_h
        ys[st["name"] or str(st["index"])] = y + 28
        ys[str(st["index"])] = y + 28
        layers = sum(1 for s in st["steps"] if s["layer"])
        last = st["index"] == len(stages) - 1
        parts.append(f'<rect x="10" y="{y}" width="190" height="56" rx="6" fill="var(--surface)" stroke="currentColor" stroke-dasharray="4 3"/>'
                     f'<text x="22" y="{y + 24}" font-size="12" font-weight="700" fill="currentColor">{_svg_esc(st["base"], 24)}</text>'
                     f'<text x="22" y="{y + 42}" font-size="10.5" fill="currentColor">base image</text>'
                     f'<path d="M200 {y + 28} L 300 {y + 28}" stroke="currentColor" stroke-width="1.4" marker-end="url(#df-arrow)"/>'
                     f'<rect x="302" y="{y}" width="{right - 302 - 40}" height="56" rx="6" fill="{"var(--amber-bg)" if last else "var(--surface)"}" stroke="currentColor"/>'
                     f'<text x="314" y="{y + 24}" font-size="13" font-weight="700" fill="currentColor">stage {st["index"] + 1}{" · " + _svg_esc(st["name"], 18) if st["name"] else ""}{" (final image)" if last else ""}</text>'
                     f'<text x="314" y="{y + 42}" font-size="11" fill="currentColor">{layers} layer{"s" if layers != 1 else ""} · {len(st["steps"])} instructions</text>')
    for st in stages:
        for src in st["copies_from"]:
            if src in ys:
                y1, y2 = ys[src], 14 + st["index"] * row_h + 28
                x = right - 20
                parts.append(f'<path d="M{x - 20} {y1 + 14} L {x + 24} {y1 + 14} L {x + 24} {y2 - 14} L {x - 20} {y2 - 14}" fill="none" stroke="currentColor" '
                             f'stroke-width="1.2" stroke-dasharray="5 3" marker-end="url(#df-arrow)"/>'
                             f'<text x="{x + 30}" y="{(y1 + y2) // 2}" font-size="10" fill="currentColor">COPY --from</text>')
    parts.append("</svg>")
    return "".join(parts)
