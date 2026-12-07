import urllib.parse

import pytest
from snapshots import Snapshots

from base.services import nav_counts, runner_pools, runners, runners_api
from runners.conftest import HEADERS, forbidden, make_pod

snap = Snapshots("runners")


def get(client, url):
    return client.get(url, headers=HEADERS)


def post(client, url, body):
    return client.post(url, data=body, headers={**HEADERS, "Content-Type": "application/x-www-form-urlencoded"})


# service

def test_parse_config_reads_labels_and_capacity():
    labels, capacity = runners.parse_config('runner:\n  capacity: 3\n  labels:\n    - "a:docker://x"\n    - b\ncache:\n  enabled: true\n')
    assert labels == ["a:docker://x", "b"] and capacity == 3
    assert runners.label_names(labels) == ["a", "b"]


def test_redact_masks_tokens_and_long_hex():
    text = "register --token abcdefghijkl1234 ok\nsecret=Zm9vYmFyYmF6\n" + "a" * 40
    out = runners.redact(text)
    assert "abcdefghijkl1234" not in out and "Zm9vYmFyYmF6" not in out and "a" * 40 not in out


def test_pools_and_fleet_from_pods_only(fake):
    pools = runners.load_pools()
    assert [p["name"] for p in pools] == ["forgejo-actions-runner"]
    assert pools[0]["desired"] == 2 and pools[0]["ready"] == 2 and pools[0]["labels"] == ["ubuntu-latest", "docker"]
    fleet = runners.build_fleet(pools, None)
    assert [r["status"] for r in fleet] == ["online", "online"]
    t = runners.tiles(fleet, False, None)
    assert t == {"online": 2, "busy": None, "idle": None, "offline": 0, "queued": None}


def test_not_ready_pod_is_starting_and_failed_is_offline(fake):
    fake.pods = [make_pod("p1", ready=False), make_pod("p2", ready=False, phase="Failed")]
    fleet = runners.build_fleet(runners.load_pools(), None)
    assert [r["status"] for r in fleet] == ["starting", "offline"]


def test_api_data_decides_busy_idle_and_lists_unmanaged(fake):
    api = [{"id": 1, "name": "forgejo-actions-runner-aaa-1", "status": "active", "labels": ["docker"], "version": "v13"},
           {"id": 2, "name": "forgejo-actions-runner-aaa-2", "status": "idle"},
           {"id": 3, "name": "old-offline", "status": "offline", "labels": ["x"]}]
    fleet = runners.build_fleet(runners.load_pools(), api)
    assert [(r["name"], r["status"], r["managed"]) for r in fleet] == [
        ("forgejo-actions-runner-aaa-1", "busy", True), ("forgejo-actions-runner-aaa-2", "idle", True),
        ("old-offline", "offline", False)]
    assert runners.tiles(fleet, True, [{}, {}]) == {"online": 2, "busy": 1, "idle": 1, "offline": 1, "queued": 2}


def test_queue_flags_label_no_pool_offers(fake, monkeypatch):
    monkeypatch.setattr(runners_api, "repo_label", lambda rid: "o/r")
    rows = runners.queue_rows([{"id": 1, "name": "build", "runs_on": ["docker"], "repo_id": 5},
                               {"id": 2, "name": "gpu", "runs_on": ["gpu"], "repo_id": 5}], runners.load_pools(), [])
    assert [r["missing"] for r in rows] == [[], ["gpu"]]


def test_unreadable_kube_is_an_error_not_zero(fake):
    fake.fail["list_pods"] = forbidden()
    with pytest.raises(runners.RunnersUnavailable, match="lacks permission"):
        runners.load_pools()
    assert runners.nav_count() is None


def test_nav_count_is_pod_count_and_registered(fake):
    assert runners.nav_count() == 2
    nav_counts.register_provider("runners", runners.nav_count)
    assert nav_counts.get_counts()["runners"] == 2
    fake.pods = []
    nav_counts.reset()
    nav_counts.register_provider("runners", runners.nav_count)
    assert nav_counts.get_counts()["runners"] is None


def test_scale_validates_and_reports_missing_permission(fake):
    assert runners.scale_pool("forgejo-actions-runner", "99")[0] is False
    assert runners.scale_pool("forgejo-actions-runner", "-1")[0] is False
    assert runners.scale_pool("forgejo-actions-runner", "two")[0] is False
    assert runners.scale_pool("nope", "1")[0] is False
    assert fake.scaled == []
    ok, msg, before, after = runners.scale_pool("forgejo-actions-runner", "4")
    assert ok and (before, after) == (2, 4) and fake.scaled == [("forgejo-actions-runner", 4)]
    fake.fail["scale_deployment"] = forbidden()
    ok, msg, *_ = runners.scale_pool("forgejo-actions-runner", "3")
    assert not ok and "deployments/scale" in msg


def test_restart_only_deletes_managed_pods(fake):
    done, problems = runners.restart_pods(["forgejo-actions-runner-aaa-1", "evil-pod"])
    assert done == ["forgejo-actions-runner-aaa-1"] and fake.deleted == done and "evil-pod" in problems[0]
    fake.fail["delete_pod"] = forbidden()
    done, problems = runners.restart_pods(["forgejo-actions-runner-aaa-2"])
    assert done == [] and "lacks permission" in problems[0]


def test_api_without_token_is_no_data(monkeypatch):
    from base.services import forgejo
    monkeypatch.setattr(forgejo, "_auth_headers", lambda: ({}, ""))
    data, err = runners_api.list_runners()
    assert data is None and "no Forgejo API token" in err


# wizard generators

GOOD = {"platform": "forgejo", "scope": "instance", "name": "gpu-pool", "image": "code.forgejo.org/forgejo/runner:13.2.2",
        "labels": "docker\ngpu:docker://node:20", "replicas": "2", "capacity": "2"}


def test_wizard_validation_rules():
    assert runner_pools.validate(1, GOOD) == {} and runner_pools.validate(2, GOOD) == {}
    assert "name" in runner_pools.validate(1, {**GOOD, "name": "Bad_Name"})
    assert "platform" in runner_pools.validate(1, {**GOOD, "platform": "github"})
    assert "scope" in runner_pools.validate(1, {**GOOD, "scope": "org"})
    assert "image" in runner_pools.validate(1, {**GOOD, "image": "no-tag"})
    assert "labels" in runner_pools.validate(2, {**GOOD, "labels": "ok\nbad label"})
    assert "labels" in runner_pools.validate(2, {**GOOD, "labels": "x:ftp://y"})
    assert "labels" in runner_pools.validate(2, {**GOOD, "labels": " "})
    assert "replicas" in runner_pools.validate(2, {**GOOD, "replicas": "11"})
    assert "capacity" in runner_pools.validate(2, {**GOOD, "capacity": "0"})


def test_generated_values_and_manifest_are_injection_safe():
    values = runner_pools.values_snippet(GOOD)
    assert 'repository: "code.forgejo.org/forgejo/runner"' in values and 'tag: "13.2.2"' in values
    assert '    - "gpu:docker://node:20"' in values and "replicas: 2" in values
    manifest = runner_pools.manifest(GOOD)
    assert "name: gpu-pool" in manifest and "secretName: forgejo-actions-runner-token" in manifest
    assert "app.kubernetes.io/name: gpu-pool" in manifest
    assert runner_pools.parse_labels("a\n# x: y")[1], "a label with a space or comment is rejected"
    cmds = runner_pools.commands(GOOD)
    assert "kubectl apply -f pool-gpu-pool.yaml" in cmds["manifest"] and "helm upgrade forgejo" in cmds["values"]


# pages

def test_fleet_page_lists_runners_and_badge(client):
    r = get(client, "/manage/runners")
    html = r.get_data(as_text=True)
    assert r.status_code == 200
    assert "forgejo-actions-runner-aaa-1" in html and "Jobs queued" in html and "n/a" in html
    assert "Forgejo's runner list is not readable" in html
    assert "not exposed by Forgejo" in html or "does not say which job" in html
    assert 'side-badge" aria-label="2 items">2<' in html
    snap.check(html, html=True)


def test_fleet_filter_by_status(client):
    html = get(client, "/manage/runners?status=offline").get_data(as_text=True)
    assert "No runner matches the filters" in html and "Showing 0 of 2 records." in html


def test_fleet_forbidden_kube_shows_banner(client, fake):
    fake.fail["list_deployments"] = forbidden()
    html = get(client, "/manage/runners").get_data(as_text=True)
    assert "could not be read" in html and "lacks permission" in html


@pytest.mark.parametrize("tab", ["pools", "queue", "groups", "registration"])
def test_tabs_render(client, tab):
    r = get(client, f"/manage/runners?tab={tab}")
    assert r.status_code == 200
    snap.check(r.get_data(as_text=True), html=True)


def test_pools_page_has_scale_flyout_and_note(client):
    html = get(client, "/manage/runners?tab=pools").get_data(as_text=True)
    assert 'id="scale-forgejo-actions-runner"' in html and 'action="/manage/runners/scale"' in html
    assert "2 of 2 ready" in html and "no autoscaler" in html


def test_registration_never_shows_a_token(client):
    html = get(client, "/manage/runners?tab=registration").get_data(as_text=True)
    assert "never reads it" in html and "Reset is not offered" in html


def test_runner_detail_overview_and_logs(client, fake):
    name = "forgejo-actions-runner-aaa-1"
    html = get(client, f"/manage/runners/detail?name={name}").get_data(as_text=True)
    assert "Pod running" in html and "restart-one" in html and "No data:" in html
    fake.logs[(name, "runner")] = "starting\ntoken=abcdefghijklmnop\n"
    logs = get(client, f"/manage/runners/detail?name={name}&tab=logs").get_data(as_text=True)
    assert "starting" in logs and "abcdefghijklmnop" not in logs
    assert "No runner named" in get(client, "/manage/runners/detail?name=ghost").get_data(as_text=True)


def test_wizard_steps_validate_and_review(client):
    first = get(client, "/manage/runners/new").get_data(as_text=True)
    assert "Step 1 of 4" in first and "GitHub (ARC) - not available" in first
    bad = get(client, "/manage/runners/new?step=1&go=next&" + urllib.parse.urlencode({**GOOD, "name": "Bad Name"}))
    assert "lowercase letters" in bad.get_data(as_text=True) and "Step 1 of 4" in bad.get_data(as_text=True)
    step2 = get(client, "/manage/runners/new?step=1&go=next&" + urllib.parse.urlencode(GOOD)).get_data(as_text=True)
    assert "Step 2 of 4" in step2
    review = get(client, "/manage/runners/new?step=3&go=next&" + urllib.parse.urlencode(GOOD)).get_data(as_text=True)
    assert "Step 4 of 4" in review and "Nothing is applied from the portal" in review and "kubectl apply -f pool-gpu-pool.yaml" in review
    snap.check(review, html=True)
    # jumping straight to review over invalid input is sent back to the invalid step
    jumped = get(client, "/manage/runners/new?step=4&" + urllib.parse.urlencode({**GOOD, "replicas": "50"})).get_data(as_text=True)
    assert "Step 2 of 4" in jumped and "between 0 and 10" in jumped


def test_scale_action_audited_and_reports_missing_rbac(client, fake, audit_log):
    r = post(client, "/manage/runners/scale", "pool=forgejo-actions-runner&replicas=3")
    assert r.status_code == 200 and "Scaled forgejo-actions-runner from 2 to 3" in r.get_data(as_text=True)
    assert audit_log == [(HEADERS["X-Auth-Request-Email"], "Scaled runner pool", "forgejo-actions-runner: 2 -> 3 replicas")]
    fake.fail["scale_deployment"] = forbidden()
    html = post(client, "/manage/runners/scale", "pool=forgejo-actions-runner&replicas=4").get_data(as_text=True)
    assert "lacks permission" in html and len(audit_log) == 1
    assert "between 0 and 10" in post(client, "/manage/runners/scale", "pool=forgejo-actions-runner&replicas=40").get_data(as_text=True)


def test_restart_action_audited_and_requires_selection(client, fake, audit_log):
    html = post(client, "/manage/runners/restart", "pod=forgejo-actions-runner-aaa-1&pod=forgejo-actions-runner-aaa-2").get_data(as_text=True)
    assert "Restarted 2 runner pod(s)" in html and len(audit_log) == 2 and len(fake.deleted) == 2
    assert "Select at least one" in post(client, "/manage/runners/restart", "x=1").get_data(as_text=True)


def test_actions_need_a_manager(client):
    for url, body in (("/manage/runners/scale", "pool=a&replicas=1"), ("/manage/runners/restart", "pod=a")):
        assert client.post(url, data=body, headers={"Content-Type": "application/x-www-form-urlencoded"}).status_code == 403
    assert client.get("/manage/runners").status_code == 403
