"""Service pages: Activity log (timespan, columns, CSV), Access control, Configuration, Webhook results, Audit CSV and
Re-provision. Behaviour is asserted explicitly; page digests are left to the shared snapshot run."""

import csv
import io
import re

import pytest

from ops.harness import HEADERS, IDENTITY
from ops.test_activity import RUNS, get_page

FORM = {**HEADERS, "Content-Type": "application/x-www-form-urlencoded"}


def text_of(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))


# Activity log -----------------------------------------------------------------------------------

def test_activity_default_timespan_hides_runs_older_than_24_hours(world, client):
    _, page = get_page(world, client, "/manage/activity", runs=RUNS)
    assert "ci-integration-reconciler-3" in page and "ci-integration-reconciler-2" in page
    assert "ci-integration-reconciler-1<" not in page  # started 2026-12-05T03:25, frozen now is 2026-12-06T12:00
    assert "1 older run outside this timespan" in text_of(page)


def test_activity_all_timespan_shows_everything(world, client):
    _, page = get_page(world, client, "/manage/activity?span=all", runs=RUNS)
    assert "ci-integration-reconciler-1<" in page
    assert "outside this timespan" not in page


def test_activity_short_timespan_and_unknown_timespan(world, client):
    _, page = get_page(world, client, "/manage/activity?span=1h", runs=RUNS)
    assert "ci-integration-reconciler-3" in page          # started 5 minutes ago
    assert "ci-integration-reconciler-2<" in page          # 30 minutes ago
    assert "x" * 60 not in page                            # started two hours ago
    _, page = get_page(world, client, "/manage/activity?span=bogus", runs=RUNS)
    assert 'aria-current="true">Last 24 hours' in page


def test_activity_columns_operation_and_run(world, client):
    _, page = get_page(world, client, "/manage/activity", runs=RUNS)
    heads = re.findall(r"<th(?:\s[^>]*)?>(.*?)</th>", page)
    assert [re.sub(r"<[^>]+>", "", h) for h in heads[1:6]] == ["Operation", "Status", "Time", "Duration", "Run"]
    assert "Reconcile integrations" in page
    assert page.count('data-bulk-item="runs"') == 2  # the running Job cannot be selected
    assert 'data-bulk-action="runs"' in page and 'form="runForm"' in page


def test_activity_counts_follow_the_timespan(world, client):
    _, page = get_page(world, client, "/manage/activity", runs=RUNS)
    assert re.search(r"Failed <span class=\"n\">1</span>", page)  # only the 10:00 failure, not the old one
    _, page = get_page(world, client, "/manage/activity?span=all", runs=RUNS)
    assert re.search(r"Failed <span class=\"n\">2</span>", page)


def test_activity_filter_links_keep_the_other_filter(world, client):
    _, page = get_page(world, client, "/manage/activity?outcome=failed&span=7d", runs=RUNS)
    assert 'href="/manage/activity?outcome=failed&amp;span=1h"' in page
    assert 'href="/manage/activity?span=7d"' in page  # "All" outcomes keeps the span


def test_activity_csv_is_the_filtered_list(world, client):
    world(runs=RUNS)
    response = client.get("/manage/activity.csv?outcome=failed&span=all", headers=HEADERS)
    assert response.status_code == 200
    assert response.headers["Content-Type"].startswith("text/csv")
    assert 'filename="ci-onboarding-activity.csv"' in response.headers["Content-Disposition"]
    rows = list(csv.reader(io.StringIO(response.get_data(as_text=True))))
    assert rows[0] == ["operation", "run", "status", "outcome", "started", "finished", "duration", "reason"]
    assert [r[1] for r in rows[1:]] == ["ci-integration-reconciler-1", "ci-integration-reconciler-" + "x" * 60]
    assert rows[1][0] == "Reconcile integrations" and rows[1][3] == "failed" and rows[1][7].startswith("BackoffLimitExceeded")
    assert rows[1][6] == "40s"


def test_activity_csv_defaults_to_24_hours_and_needs_a_manager(world, client):
    world(runs=RUNS)
    rows = list(csv.reader(io.StringIO(client.get("/manage/activity.csv", headers=HEADERS).get_data(as_text=True))))
    assert len(rows) == 4  # header plus the three runs of the last 24 hours
    world(runs=RUNS, managers=["someone@else.nl"])
    assert client.get("/manage/activity.csv", headers=HEADERS).status_code == 403
    assert client.get("/manage/activity.csv").status_code == 403


# Access control ---------------------------------------------------------------------------------

def rows_of(page):
    body = page.split("<tbody>", 1)[1].split("</tbody>", 1)[0]
    return [[re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", c)).strip() for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.DOTALL)]
            for row in re.findall(r"<tr>(.*?)</tr>", body, re.DOTALL)]


def test_access_control_columns_types_and_own_row(world, client):
    managers = [IDENTITY, "octo-niels", "team:ITlusions/platform", "plain@example.test"]
    _, page = get_page(world, client, "/manage/managers", managers=managers, owners=["Octo-Niels"])
    assert "Access control (IAM)" in page and "Role assignments (4)" in page
    assert re.findall(r"<th(?:\s[^>]*)?>(.*?)</th>", page)[:4] == ["Name", "Type", "Role", "Scope"]
    rows = {r[0]: r for r in rows_of(page)}
    assert rows[f"{IDENTITY} (you)"][1:4] == ["User", "Manager", "This portal"]
    assert rows["octo-niels"][1] == "GitHub owner"
    assert rows["ITlusions/platform"][1] == "Team"
    assert rows["plain@example.test"][1] == "User"
    assert "Managers can open this portal, edit integrations and add other managers." in page
    # Remove exists for every row except your own.
    assert page.count('action="/manage/managers/remove"') == 3
    assert f'name="identity" value="{IDENTITY}"' not in page


def test_access_control_owner_type_is_omitted_when_github_is_unreadable(world, client):
    _, page = get_page(world, client, "/manage/managers", managers=[IDENTITY, "octo-niels"], owners=[])
    assert "GitHub owner</td>" not in page


def test_add_flyout_keeps_autocomplete_and_has_team_checkbox(world, client):
    _, page = get_page(world, client, "/manage/managers")
    assert 'id="mgrInput"' in page and 'id="mgrList"' in page and "/manage/directory.json" in page
    assert re.search(r'<input type="checkbox" name="is_team" value="1" id="mgrTeam">\s*This is a team', page)
    assert "Email, GitHub login or org/team" in page


def test_cannot_remove_yourself(world, client):
    new = world(managers=[IDENTITY, "other@example.test"])
    response = client.post("/manage/managers/remove", data=f"identity={IDENTITY}", headers=FORM)
    assert response.status_code == 200 and "you can" in response.get_data(as_text=True)
    assert new.calls == []


# Configuration ----------------------------------------------------------------------------------

def test_configuration_rows_and_schedule(world, client):
    schedule = {"schedule": "*/5 * * * *", "name": "r-ci-integration-reconciler", "suspended": False, "reading": "every 5 minutes"}
    _, page = get_page(world, client, "/manage/configuration", schedule=schedule)
    names = [r[0] for r in rows_of(page)]
    assert names == ["allowedOrgs", "defaultAuthStrategy", "defaultTeamName", "defaultScope", "skipForks", "skipArchived",
                     "defaultConfigureGithub", "githubAccess", "autoRotateAudience", "audienceGraceHours",
                     "reconcileInterval"]
    row = {r[0]: r for r in rows_of(page)}
    assert row["reconcileInterval"][1] == "*/5 * * * * every 5 minutes"
    assert row["reconcileInterval"][2].startswith("CronJob")
    assert row["skipForks"][2] == "values.yaml" and row["skipArchived"][2] == "values.yaml"
    assert "Show values" in page


def test_configuration_survives_an_unreadable_cronjob(world, client):
    status, page = get_page(world, client, "/manage/configuration", schedule=None)
    assert status == 200
    row = {r[0]: r for r in rows_of(page)}
    assert row["reconcileInterval"][1].startswith("unavailable")


@pytest.mark.parametrize("cron,reading", [
    ("*/5 * * * *", "every 5 minutes"), ("*/1 * * * *", "every minute"), ("* * * * *", "every minute"),
    ("0 */2 * * *", "every 2 hours"), ("0 * * * *", "every hour"), ("17 3 * * 1", ""),
])
def test_describe_schedule(cron, reading):
    from base.services.reconcile_schedule import describe_schedule
    assert describe_schedule(cron) == reading


def test_read_reconcile_schedule_picks_the_reconciler_cronjob(monkeypatch):
    import json

    from base.services import kube, reconcile_schedule

    def cronjob(name, label, schedule, suspend=False):
        return {"metadata": {"name": name}, "spec": {"schedule": schedule, "suspend": suspend, "jobTemplate": {"spec": {"template": {
            "metadata": {"labels": {"app.kubernetes.io/name": label}}}}}}}

    class Batch:
        def __init__(self, items, fail=False):
            self.items, self.fail = items, fail

        def list_namespaced_cron_job(self, namespace, _preload_content=True):
            if self.fail:
                raise RuntimeError("forbidden")
            return type("R", (), {"data": json.dumps({"items": self.items})})()

    items = [cronjob("pull-secret", "other", "0 0 * * *"), cronjob("rel-ci-integration-reconciler", "ci-integration-reconciler", "*/10 * * * *", True)]
    monkeypatch.setattr(kube, "get_kube", lambda: type("K", (), {"_batch": Batch(items)})())
    assert reconcile_schedule.read_reconcile_schedule() == {
        "schedule": "*/10 * * * *", "name": "rel-ci-integration-reconciler", "suspended": True, "reading": "every 10 minutes"}
    monkeypatch.setattr(kube, "get_kube", lambda: type("K", (), {"_batch": Batch([items[0]])})())
    assert reconcile_schedule.read_reconcile_schedule() is None
    monkeypatch.setattr(kube, "get_kube", lambda: type("K", (), {"_batch": Batch([], fail=True)})())
    assert reconcile_schedule.read_reconcile_schedule() is None


# Webhook deliveries -----------------------------------------------------------------------------

@pytest.mark.parametrize("delivery,label,failed,reason", [
    ({"status_code": 201, "response": "created CIIntegration x"}, "Onboarded", False, ""),
    ({"status_code": 200, "response": "ci integration already exists, skipping"}, "Ignored", False, "already onboarded"),
    ({"status_code": 200, "response": "ignored: fork"}, "Ignored", False, "fork"),
    ({"status_code": 200, "response": "ignored: archived"}, "Ignored", False, "archived"),
    ({"status_code": 200, "response": "ignored: owner evil"}, "Ignored", False, "org not allowed"),
    ({"status_code": 401, "response": "invalid signature"}, "Rejected", True, "invalid signature"),
    ({"status_code": 403, "status": "Forbidden", "response": ""}, "Rejected", True, "Forbidden"),
    ({"status_code": 503, "response": "not configured"}, "Rejected", True, "app not configured"),
    ({"status_code": 500, "status": "Internal Server Error", "response": "boom"}, "Failed", True, "Internal Server Error"),
    ({"status_code": 0, "response": ""}, "Failed", True, "no response"),
    ({"status_code": 204, "response": "fine"}, "OK", False, ""),
])
def test_delivery_labels(delivery, label, failed, reason):
    from base.views.webhooks import classify_delivery
    result = classify_delivery(delivery)
    assert (result["label"], result["failed"], result["reason"]) == (label, failed, reason)


def test_webhooks_page_shows_event_action_and_redeliver_only_when_failed(world, client):
    from ops.test_webhooks import DELIVERIES
    _, page = get_page(world, client, "/manage/webhooks", deliveries=DELIVERIES)
    assert "<code>repository.created</code>" in page
    assert "Onboarded" in page and "Rejected" in page and "Ignored" in page
    failed_ids = {d["id"] for d in DELIVERIES if d["status_code"] in (0, 401, 503, 500)}
    assert page.count('action="/manage/webhooks/redeliver"') == len(failed_ids)


# Audit log --------------------------------------------------------------------------------------

def test_audit_csv_neutralises_formulas_and_contains_every_entry(world, client):
    entries = [{"at": "2026-12-06T11:58:00+00:00", "who": "a@b.test", "action": "Added manager", "target": "=cmd()"}] * 250
    world(audit=entries)
    response = client.get("/manage/audit.csv", headers=HEADERS)
    rows = list(csv.reader(io.StringIO(response.get_data(as_text=True))))
    assert len(rows) == 251 and rows[1][3] == "'=cmd()"
    assert response.headers["Content-Disposition"] == 'attachment; filename="ci-onboarding-audit.csv"'
    _, page = get_page(world, client, "/manage/audit", audit=entries)
    assert "Showing the latest 200 of 250 entries" in page


# Re-provision -----------------------------------------------------------------------------------

@pytest.fixture
def repos(monkeypatch):
    from base.services import reprovision as lookup
    from base.views import reprovision as view

    state = {"repos": {"ITlusions": [{"name": "ITL.Docs", "archived": False}, {"name": "ITL.Archive", "archived": True},
                                       {"name": "ITL.Web", "archived": False}]}, "provisioned": []}
    monkeypatch.setattr(lookup, "list_org_repos", lambda org: state["repos"].get(org))
    monkeypatch.setattr(view, "ALLOWED_ORGS", {"ITlusions"})
    monkeypatch.setattr(view, "SKIP_ARCHIVED", True)

    def provision(org, repo):
        state["provisioned"].append(f"{org}/{repo}")
        return True, f"created {repo}-ci"

    monkeypatch.setattr(view.github, "provision_repo", provision)
    return state


def test_reprovision_marks_archived_repos_skipped(world, client, repos):
    _, page = get_page(world, client, "/manage/reprovision", cis=[{"name": "itl-docs-ci"}])
    assert "ITlusions (3)" in page
    assert "ITL.Archive <span class=\"muted small\">archived, skipped</span>" in page
    assert "ITL.Docs <span class=\"muted small\">has integration</span>" in page
    archived_box = re.search(r'<input type="checkbox" name="org_repo" value="ITlusions/ITL.Archive"[^>]*>', page).group(0)
    assert " disabled" in archived_box
    assert " disabled" not in re.search(r'<input type="checkbox" name="org_repo" value="ITlusions/ITL.Web"[^>]*>', page).group(0)


def test_reprovision_archived_repo_is_labelled_but_selectable_when_skip_is_off(world, client, repos, monkeypatch):
    from base.views import reprovision as view
    monkeypatch.setattr(view, "SKIP_ARCHIVED", False)
    _, page = get_page(world, client, "/manage/reprovision")
    assert "ITL.Archive <span class=\"muted small\">archived</span>" in page
    assert " disabled" not in re.search(r'<input type="checkbox" name="org_repo" value="ITlusions/ITL.Archive"[^>]*>', page).group(0)


def test_reprovision_post_skips_archived_and_keeps_the_contract(world, client, repos):
    new = world()
    body = "org_repo=ITlusions%2FITL.Web&org_repo=ITlusions%2FITL.Archive"
    response = client.post("/manage/reprovision", data=body, headers=FORM)
    page = text_of(response.get_data(as_text=True))
    assert response.status_code == 200
    assert repos["provisioned"] == ["ITlusions/ITL.Web"]
    assert "ITlusions/ITL.Archive: skipped, archived (skipArchived is on)" in page
    assert "ITlusions/ITL.Web: created ITL.Web-ci" in page
    assert ("audit", IDENTITY, "Re-provisioned", "ITlusions/ITL.Web") in new.calls
    assert not any(c[0] == "audit" and c[3] == "ITlusions/ITL.Archive" for c in new.calls)


def test_reprovision_post_without_flags_behaves_as_before(world, client, repos):
    repos["repos"].clear()  # lookup unavailable: nothing is known to be archived, so the repo is provisioned
    world()
    client.post("/manage/reprovision", data="org_repo=ITlusions%2FITL.Archive", headers=FORM)
    assert repos["provisioned"] == ["ITlusions/ITL.Archive"]


def test_reprovision_post_needs_a_manager(world, client, repos):
    world(managers=["someone@else.nl"])
    assert client.post("/manage/reprovision", data="org_repo=ITlusions%2FITL.Web", headers=FORM).status_code == 403
    assert repos["provisioned"] == []


def test_list_org_repos_keeps_archived_flag_and_pages(monkeypatch):
    import json

    from base.services import github
    from base.services import reprovision as lookup

    pages = {1: {"total_count": 3, "repositories": [{"name": "b", "archived": True}, {"name": "a"}]},
             2: {"total_count": 3, "repositories": [{"name": "c", "archived": False}]}}
    seen = []

    class Conn:
        def __init__(self, *a, **k):
            self.page = 0

        def request(self, method, path, headers=None):
            seen.append(path)
            self.page = int(path.rsplit("page=", 1)[1])

        def getresponse(self):
            data = json.dumps(pages[self.page]).encode()
            return type("R", (), {"status": 200, "read": lambda s: data})()

        def close(self):
            pass

    monkeypatch.setattr(github, "installation_token", lambda org: "t")
    monkeypatch.setattr(lookup.http.client, "HTTPSConnection", Conn)
    assert lookup.list_org_repos("o") == [{"name": "a", "archived": False}, {"name": "b", "archived": True},
                                         {"name": "c", "archived": False}]
    assert len(seen) == 2


def test_list_org_repos_retries_once_then_gives_up(monkeypatch):
    from base.services import github
    from base.services import reprovision as lookup

    calls = []

    class Conn:
        def __init__(self, *a, **k):
            pass

        def request(self, *a, **k):
            calls.append(1)
            raise OSError("dns")

        def close(self):
            pass

    monkeypatch.setattr(github, "installation_token", lambda org: "t")
    monkeypatch.setattr(lookup.http.client, "HTTPSConnection", Conn)
    monkeypatch.setattr(lookup, "RETRY_DELAY_SECONDS", 0)
    assert lookup.list_org_repos("o") is None
    assert len(calls) == lookup.ATTEMPTS