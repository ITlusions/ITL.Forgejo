from ops.harness import HEADERS, check_html, snap

RUN_LONG = "ci-integration-reconciler-" + "x" * 60
RUNS = [
    {"name": "ci-integration-reconciler-3", "startTime": "2026-12-06T11:55:00Z", "completionTime": "", "outcome": "running"},
    {"name": "ci-integration-reconciler-2", "startTime": "2026-12-06T11:30:00Z", "completionTime": "2026-12-06T11:30:12Z",
     "outcome": "succeeded"},
    {"name": "ci-integration-reconciler-1", "startTime": "2026-12-05T03:25:00Z", "completionTime": "2026-12-05T03:25:40Z",
     "outcome": "failed", "reason": "BackoffLimitExceeded <b>"},
    {"name": RUN_LONG, "startTime": "2026-12-06T10:00:00Z", "completionTime": "", "outcome": "failed"},
]
DETAIL = {
    "name": "ci-integration-reconciler-1", "outcome": "failed", "startTime": "2026-12-05T03:25:00Z",
    "completionTime": "2026-12-05T03:25:40Z", "conditions": ["Failed"], "message": "Job has reached the specified backoff limit",
    "attempts": 2, "failedPods": 2, "pod": "ci-integration-reconciler-1-abc", "podPhase": "Failed", "exit": "Error (exit 1)",
    "logs": "line one\nline <two> & three\n\nlast",
}
DETAIL_RUNNING = {**DETAIL, "name": "ci-integration-reconciler-3", "outcome": "running", "completionTime": "", "pod": "",
                  "podPhase": "", "exit": "", "conditions": [], "message": "", "attempts": 0, "failedPods": 0, "logs": ""}


def get_page(world, client, path, **data):
    world(**data)
    response = client.get(path, headers=HEADERS)
    return response.status_code, response.get_data(as_text=True)


def test_activity_empty(world, client):
    status, text = get_page(world, client, "/manage/activity")
    assert status == 200
    check_html(text)


def test_activity_all_and_filters(world, client):
    for query in ("", "?outcome=failed", "?outcome=succeeded", "?outcome=running", "?outcome=bogus"):
        status, text = get_page(world, client, "/manage/activity" + query, runs=RUNS)
        assert status == 200
        check_html(text)


def test_activity_run_detail(world, client):
    for detail in (DETAIL, DETAIL_RUNNING):
        path = "/manage/activity/run?name=" + detail["name"]
        status, text = get_page(world, client, path, run_details={detail["name"]: detail})
        assert status == 200
        check_html(text)


def test_activity_run_missing(world, client):
    status, text = get_page(world, client, "/manage/activity/run?name=gone")
    assert status == 404
    check_html(text)


def test_activity_run_without_query_is_plain_404(world, client):
    assert get_page(world, client, "/manage/activity/run") == (404, "not found")


def check_post(world, client, path, body, **data):
    new = world(**data)
    response = client.post(path, data=body, headers={**HEADERS, "Content-Type": "application/x-www-form-urlencoded"})
    assert response.status_code == 200
    check_html(response.get_data(as_text=True))
    snap.check([list(call) for call in new.calls])
    return new.calls


def test_delete_selected(world, client):
    calls = check_post(world, client, "/manage/activity/delete", "name=ci-integration-reconciler-2&name=ci-integration-reconciler-1",
                       runs=RUNS)
    assert calls[0] == ("delete_runs", ["ci-integration-reconciler-2", "ci-integration-reconciler-1"])
    assert calls[1][2] == "Removed reconciler runs"


def test_delete_single_and_skipped(world, client):
    check_post(world, client, "/manage/activity/delete", "name=ci-integration-reconciler-3", runs=RUNS,
               delete_result=([], ["ci-integration-reconciler-3"]))
    check_post(world, client, "/manage/activity/delete", "name=a&name=b", runs=RUNS, delete_result=(["a"], ["b"]))


def test_delete_nothing_selected(world, client):
    check_post(world, client, "/manage/activity/delete", "", runs=RUNS)


def test_clear_skips_running(world, client):
    calls = check_post(world, client, "/manage/activity/clear", "", runs=RUNS)
    assert "ci-integration-reconciler-3" not in calls[0][1]
    assert len(calls[0][1]) == 3


def test_not_a_manager_is_rejected_with_the_reference_page(world, client):
    status, text = get_page(world, client, "/manage/activity", managers=["someone@else.nl"])
    assert status == 403
    check_html(text)