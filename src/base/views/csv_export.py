"""CSV download helper shared by the list pages (Activity log, Access failures, ...): one place for the
quoting rules and the attachment headers, so every "Export to CSV" behaves like /manage/audit.csv.

    return csv_response("ci-onboarding-activity.csv", ["when", "run", "outcome"], rows)

Call it from a route that already passed ``require_manager`` (the data feeds and pages do).
"""

import csv
import io

from flask import Response

from base.portal import respond

# A cell starting with one of these is read as a formula by spreadsheet programs; a leading quote
# neutralises it. Only strings are touched: numbers pass through unchanged.
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _safe_cell(value):
    if value is None:
        return ""
    if isinstance(value, str) and value.startswith(_FORMULA_PREFIXES):
        return "'" + value
    return value


def csv_text(header: list, rows) -> str:
    """The CSV document (CRLF line ends, minimal quoting) for ``header`` and an iterable of row sequences."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(header)
    for row in rows:
        writer.writerow([_safe_cell(c) for c in row])
    return buf.getvalue()


def csv_response(filename: str, header: list, rows) -> Response:
    """A 200 ``text/csv`` attachment named ``filename`` (a plain file name: no path characters)."""
    safe_name = "".join(ch for ch in filename if ch.isalnum() or ch in "._-") or "export.csv"
    response = respond(200, csv_text(header, rows), content_type="text/csv")
    response.headers["Content-Disposition"] = f'attachment; filename="{safe_name}"'
    return response
