import csv
import io
import json

from ops.harness import HEADERS, IDENTITY, assert_same_html, legacy_request
from ops.test_activity import both

ENTRIES = [
    {"at": "2026-12-06T11:58:00+00:00", "who": IDENTITY, "action": "Added manager", "target": "a@b.test"},
    {"at": "2026-12-05T11:58:00+00:00", "who": "system", "action": "Removed <b>x</b>", "target": "target, with comma & \"quote\""},
    {"who": "legacy-entry-without-timestamp"},
]


def test_audit_empty_and_filled(worlds, client):
    for entries in ([], ENTRIES, [ENTRIES[0]] * 250):
        legacy_out, new_out = both(worlds, client, "/manage/audit", audit=entries)
        assert legacy_out[0] == new_out[0] == 200
        assert_same_html(legacy_out[1], new_out[1])


def test_audit_page_is_capped_at_200_rows(worlds, client):
    _, new_out = both(worlds, client, "/manage/audit", audit=[ENTRIES[0]] * 250)
    assert new_out[1].count("Added manager") == 200


def test_configuration(worlds, client):
    legacy_out, new_out = both(worlds, client, "/manage/configuration")
    assert legacy_out[0] == new_out[0] == 200
    assert_same_html(legacy_out[1], new_out[1])


def test_audit_csv_matches_legacy(worlds, client):
    old, _new = worlds(audit=ENTRIES)
    status, text, _ctype, extra = legacy_request(old, "GET", "/manage/audit.csv")
    response = client.get("/manage/audit.csv", headers=HEADERS)
    assert status == response.status_code == 200
    assert response.get_data(as_text=True) == text
    assert response.headers["Content-Type"].startswith("text/csv")
    assert response.headers["Content-Disposition"] == extra["Content-Disposition"]
    rows = list(csv.reader(io.StringIO(text)))
    assert rows[0] == ["when", "who", "action", "target"]


CIS = [
    {"namespace": "forgejo", "name": "itl-website-ci", "repoOrg": "ITlusions", "repoName": "ITL.Website", "repoNames": [],
     "phase": "Ready", "message": ""},
    {"namespace": "forgejo", "name": "itl-portal-ci", "repoOrg": "ITlusions", "repoName": "", "repoNames": ["A", "B"],
     "phase": "Failed", "message": "PUT .../teams -> HTTP 404"},
    {"namespace": "forgejo", "name": "pending-ci", "repoOrg": "ITlusions", "repoName": "P", "repoNames": [], "phase": "",
     "message": "", "deleteRequested": True},
]


def test_json_feeds_match_legacy(worlds, client):
    directory = [{"kind": "user", "value": "someuser", "label": "Some User", "sub": "x", "avatar": "https://a?v=4"},
                 {"kind": "team", "value": "ITlusions/platform", "label": "platform", "sub": "3", "avatar": ""}]
    for path in ("/manage/search.json", "/manage/notifications.json", "/manage/directory.json"):
        for app_configured in (True, False):
            old, _new = worlds(cis=CIS, directory=directory, app_configured=app_configured)
            status, text, _ctype, _ = legacy_request(old, "GET", path)
            response = client.get(path, headers=HEADERS)
            assert status == response.status_code == 200
            assert json.loads(text) == response.get_json()
            assert response.headers["Content-Type"].startswith("application/json")


def test_feeds_require_identity(worlds, client):
    old, _new = worlds()
    status, text, _c, _ = legacy_request(old, "GET", "/manage/search.json", headers={})
    response = client.get("/manage/search.json")
    assert status == response.status_code == 403
    assert response.get_data(as_text=True) == text
