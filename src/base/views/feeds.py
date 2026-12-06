"""Data feeds: the search palette, notifications bell, manager directory and audit export."""

import csv
import io
import json

from flask import Response

from base.layout import _attention_items, _search_items
from base.portal import require_manager, respond
from base.services import audit, ciintegrations, github


def data_feed(path: str):
    identity = require_manager()
    if isinstance(identity, Response):
        return identity
    if path == "/manage/audit.csv":
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["when", "who", "action", "target"])
        for e in audit.read_audit():
            writer.writerow([e.get("at", ""), e.get("who", ""), e.get("action", ""), e.get("target", "")])
        response = respond(200, buf.getvalue(), content_type="text/csv")
        response.headers["Content-Disposition"] = 'attachment; filename="ci-onboarding-audit.csv"'
        return response
    if path == "/manage/directory.json":
        return respond(200, json.dumps(github.list_org_directory()), content_type="application/json")
    cis = ciintegrations.list_ciintegrations()
    data = _search_items(cis) if path == "/manage/search.json" else _attention_items(cis)
    return respond(200, json.dumps(data), content_type="application/json")

