import csv
import io

from ops.harness import HEADERS, IDENTITY, check_html, snap
from ops.test_activity import get_page

ENTRIES = [
    {"at": "2026-12-06T11:58:00+00:00", "who": IDENTITY, "action": "Added manager", "target": "a@b.test"},
    {"at": "2026-12-05T11:58:00+00:00", "who": "system", "action": "Removed <b>x</b>", "target": "target, with comma & \"quote\""},
    {"who": "entry-without-timestamp"},
]


def test_audit_empty_and_filled(world, client):
    for entries in ([], ENTRIES, [ENTRIES[0]] * 250):
        status, text = get_page(world, client, "/manage/audit", audit=entries)
        assert status == 200
        check_html(text)


def test_audit_page_is_capped_at_200_rows(world, client):
    _, text = get_page(world, client, "/manage/audit", audit=[ENTRIES[0]] * 250)
    assert text.count("Added manager") == 200


def test_configuration(world, client):
    status, text = get_page(world, client, "/manage/configuration")
    assert status == 200
    check_html(text)


def test_audit_csv_matches_reference(world, client):
    world(audit=ENTRIES)
    response = client.get("/manage/audit.csv", headers=HEADERS)
    assert response.status_code == 200
    text = response.get_data(as_text=True)
    snap.check(text)
    assert response.headers["Content-Type"].startswith("text/csv")
    assert response.headers["Content-Disposition"] == 'attachment; filename="ci-onboarding-audit.csv"'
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


def test_json_feeds_match_reference(world, client):
    directory = [{"kind": "user", "value": "someuser", "label": "Some User", "sub": "x", "avatar": "https://a?v=4"},
                 {"kind": "team", "value": "ITlusions/platform", "label": "platform", "sub": "3", "avatar": ""}]
    for path in ("/manage/search.json", "/manage/notifications.json", "/manage/directory.json"):
        for app_configured in (True, False):
            world(cis=CIS, directory=directory, app_configured=app_configured)
            response = client.get(path, headers=HEADERS)
            assert response.status_code == 200
            snap.check(response.get_json())
            assert response.headers["Content-Type"].startswith("application/json")


def test_feeds_require_identity(world, client):
    world()
    response = client.get("/manage/search.json")
    assert response.status_code == 403
    snap.check(response.get_data(as_text=True))