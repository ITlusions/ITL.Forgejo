from ops.harness import HEADERS, assert_same_html, legacy_request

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


def both(worlds, client, path, **data):
    old, _new = worlds(**data)
    status, text, _ctype, _ = legacy_request(old, "GET", path)
    response = client.get(path, headers=HEADERS)
    return (status, text), (response.status_code, response.get_data(as_text=True))


def test_activity_empty(worlds, client):
    legacy_out, new_out = both(worlds, client, "/manage/activity")
    assert legacy_out[0] == new_out[0] == 200
    assert_same_html(legacy_out[1], new_out[1])


def test_activity_all_and_filters(worlds, client):
    for query in ("", "?outcome=failed", "?outcome=succeeded", "?outcome=running", "?outcome=bogus"):
        legacy_out, new_out = both(worlds, client, "/manage/activity" + query, runs=RUNS)
        assert legacy_out[0] == new_out[0] == 200
        assert_same_html(legacy_out[1], new_out[1])


def test_activity_run_detail(worlds, client):
    for detail in (DETAIL, DETAIL_RUNNING):
        path = "/manage/activity/run?name=" + detail["name"]
        legacy_out, new_out = both(worlds, client, path, run_details={detail["name"]: detail})
        assert legacy_out[0] == new_out[0] == 200
        assert_same_html(legacy_out[1], new_out[1])


def test_activity_run_missing(worlds, client):
    legacy_out, new_out = both(worlds, client, "/manage/activity/run?name=gone")
    assert legacy_out[0] == new_out[0] == 404
    assert_same_html(legacy_out[1], new_out[1])


def test_activity_run_without_query_is_plain_404(worlds, client):
    legacy_out, new_out = both(worlds, client, "/manage/activity/run")
    assert legacy_out == new_out == (404, "not found")


def post(worlds, client, path, body, **data):
    old, new = worlds(**data)
    status, text, _ctype, _ = legacy_request(old, "POST", path, body=body.encode())
    response = client.post(path, data=body, headers={**HEADERS, "Content-Type": "application/x-www-form-urlencoded"})
    return (old, status, text), (new, response.status_code, response.get_data(as_text=True))


def check_post(worlds, client, path, body, **data):
    (old, ls, lt), (new, ns, nt) = post(worlds, client, path, body, **data)
    assert ls == ns == 200
    assert_same_html(lt, nt)
    assert old.calls == new.calls
    return new.calls


def test_delete_selected(worlds, client):
    calls = check_post(worlds, client, "/manage/activity/delete", "name=ci-integration-reconciler-2&name=ci-integration-reconciler-1",
                       runs=RUNS)
    assert calls[0] == ("delete_runs", ["ci-integration-reconciler-2", "ci-integration-reconciler-1"])
    assert calls[1][2] == "Removed reconciler runs"


def test_delete_single_and_skipped(worlds, client):
    check_post(worlds, client, "/manage/activity/delete", "name=ci-integration-reconciler-3", runs=RUNS,
               delete_result=([], ["ci-integration-reconciler-3"]))
    check_post(worlds, client, "/manage/activity/delete", "name=a&name=b", runs=RUNS, delete_result=(["a"], ["b"]))


def test_delete_nothing_selected(worlds, client):
    check_post(worlds, client, "/manage/activity/delete", "", runs=RUNS)


def test_clear_skips_running(worlds, client):
    calls = check_post(worlds, client, "/manage/activity/clear", "", runs=RUNS)
    assert "ci-integration-reconciler-3" not in calls[0][1]
    assert len(calls[0][1]) == 3


def test_not_a_manager_is_rejected_like_legacy(worlds, client):
    old, _new = worlds(managers=["someone@else.nl"])
    status, text, _c, _ = legacy_request(old, "GET", "/manage/activity")
    response = client.get("/manage/activity", headers=HEADERS)
    assert status == response.status_code == 403
    assert_same_html(text, response.get_data(as_text=True))
