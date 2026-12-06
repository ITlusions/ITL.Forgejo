"""Compare two HTML documents ignoring insignificant whitespace between tags."""

import re


def normalize(html: str) -> str:
    html = re.sub(r"<!--.*?-->", "", html, flags=re.DOTALL)
    html = re.sub(r"\s+", " ", html)
    html = re.sub(r"\s*(<[^>]+>)\s*", r"\1", html)
    return html.strip()


def same(a: str, b: str) -> bool:
    return normalize(a) == normalize(b)


def first_difference(a: str, b: str, context: int = 80) -> str:
    na, nb = normalize(a), normalize(b)
    for i, (x, y) in enumerate(zip(na, nb)):
        if x != y:
            return f"at {i}: reference ...{na[max(0, i - context):i + context]}... new ...{nb[max(0, i - context):i + context]}..."
    return "one document is a prefix of the other" if na != nb else "identical"
