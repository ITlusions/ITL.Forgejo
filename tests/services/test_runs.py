from base.config.settings import CR_NAMESPACE as NS
from base.services import runs

LABEL = {"app.kubernetes.io/name": "ci-integration-reconciler"}


def _job(name, created, labels=LABEL, **status):
    return {"metadata": {"name": name, "creationTimestamp": created, "labels": dict(labels)}, "status": status}


def _pod(name, job, created, exit_code=None, reason=None, phase="Failed"):
    terminated = {"exitCode": exit_code}
    if reason:
        terminated["reason"] = reason
    return {
        "metadata": {"name": name, "creationTimestamp": created, "labels": {**LABEL, "job-name": job}},
        "spec": {"containers": [{"name": "main"}]},
        "status": {"phase": phase, "containerStatuses": [{"name": "main", "state": {"terminated": terminated}}]
                   if exit_code is not None else []},
    }


def _world(fake):
    fake.jobs[(NS, "r1")] = _job("r1", "2026-01-01T00:00:00Z", succeeded=1, startTime="s1", completionTime="c1")
    fake.jobs[(NS, "r2")] = _job("r2", "2026-01-02T00:00:00Z", failed=1, startTime="s2")
    fake.jobs[(NS, "r3")] = _job("r3", "2026-01-03T00:00:00Z", startTime="s3")
    fake.jobs[(NS, "other")] = _job("other", "2026-01-04T00:00:00Z", labels={"app": "x"}, succeeded=1)
    fake.pods.append(_pod("r2-abc", "r2", "2026-01-02T00:00:01Z", exit_code=2, reason="Error"))
    fake.logs["r2-abc"] = "boom\n"


def test_list_recent_newest_first_with_reason(fake_kube):
    _world(fake_kube)
    out = runs.list_recent_reconciler_runs()
    assert [r["name"] for r in out] == ["r3", "r2", "r1"]  # unlabelled Job excluded
    assert out[0] == {"name": "r3", "startTime": "s3", "completionTime": "", "outcome": "running", "reason": ""}
    assert out[1]["outcome"] == "failed" and out[1]["reason"] == "exit 2 · Error"
    assert out[2]["outcome"] == "succeeded"


def test_list_recent_limit_and_error(fake_kube):
    _world(fake_kube)
    assert [r["name"] for r in runs.list_recent_reconciler_runs(limit=2)] == ["r3", "r2"]
    fake_kube.fail_with["list_pods"] = RuntimeError("x")  # reasons are optional
    assert runs.list_recent_reconciler_runs()[1]["reason"] == ""
    fake_kube.fail_with["list_jobs"] = RuntimeError("x")
    assert runs.list_recent_reconciler_runs() == []


def test_get_run_details(fake_kube):
    _world(fake_kube)
    run = runs.get_reconciler_run("r2")
    assert run["outcome"] == "failed" and run["pod"] == "r2-abc" and run["podPhase"] == "Failed"
    assert run["exit"] == "exit code 2 (Error)" and run["logs"] == "boom\n"
    assert run["attempts"] == 1 and run["failedPods"] == 1 and run["created"] == "2026-01-02T00:00:00Z"
    assert set(run) == {"name", "outcome", "startTime", "completionTime", "created", "conditions", "message",
                        "attempts", "failedPods", "pod", "podPhase", "exit", "logs"}


def test_get_run_log_failure_text(fake_kube):
    _world(fake_kube)
    fake_kube.logs["r2-abc"] = RuntimeError("  pod gone  ")
    assert runs.get_reconciler_run("r2")["logs"] == "(logs unavailable: pod gone)"


def test_get_run_rejects_foreign_missing_and_bad_names(fake_kube):
    _world(fake_kube)
    assert runs.get_reconciler_run("other") is None
    assert runs.get_reconciler_run("missing") is None
    assert runs.get_reconciler_run("../x") is None and runs.get_reconciler_run("") is None
    fake_kube.fail_with["get_job"] = RuntimeError("x")
    assert runs.get_reconciler_run("r1") is None


def test_delete_safety_rules(fake_kube):
    _world(fake_kube)
    deleted, skipped = runs.delete_reconciler_runs(["r1", "r2", "r3", "other", "missing"])
    assert deleted == ["r1", "r2"] and skipped == ["r3", "other", "missing"]
    assert fake_kube.deleted_jobs == ["r1", "r2"]
    assert (NS, "other") in fake_kube.jobs and (NS, "r3") in fake_kube.jobs


def test_delete_failure_is_skipped(fake_kube):
    _world(fake_kube)
    fake_kube.fail_with["delete_job"] = RuntimeError("forbidden")
    assert runs.delete_reconciler_runs(["r1"]) == ([], ["r1"])
