"""runs.list_reconciler_runs_since: a time window instead of the last N Jobs."""

from datetime import UTC, datetime

from services.fakes import FakeKube

from base.config.settings import CR_NAMESPACE as NS
from base.services import runs

NOW = datetime(2026, 12, 6, 12, 0, 0, tzinfo=UTC)
LABEL = {"app.kubernetes.io/name": "ci-integration-reconciler"}


def run(name, start, outcome="succeeded"):
    return {"name": name, "startTime": start, "completionTime": "", "outcome": outcome, "reason": ""}


def test_keeps_only_runs_inside_the_window_newest_first(monkeypatch):
    listing = [
        run("new", "2026-12-06T11:00:00Z"),
        run("edge", "2026-12-05T12:00:01Z"),
        run("old", "2026-12-05T11:59:59Z"),
        run("ancient", "2026-11-01T00:00:00Z"),
    ]
    monkeypatch.setattr(runs, "list_recent_reconciler_runs", lambda limit=10: listing)
    assert [r["name"] for r in runs.list_reconciler_runs_since(24, now=NOW)] == ["new", "edge"]


def test_window_size_is_in_hours(monkeypatch):
    listing = [run("a", "2026-12-06T11:30:00Z"), run("b", "2026-12-06T09:00:00Z")]
    monkeypatch.setattr(runs, "list_recent_reconciler_runs", lambda limit=10: listing)
    assert [r["name"] for r in runs.list_reconciler_runs_since(1, now=NOW)] == ["a"]
    assert [r["name"] for r in runs.list_reconciler_runs_since(4, now=NOW)] == ["a", "b"]


def test_unplaceable_runs_are_kept_not_hidden(monkeypatch):
    # A Job that never started has no startTime; dropping a failure from the chart would hide a problem.
    listing = [run("never-started", "", "failed"), run("garbled", "not a time", "failed")]
    monkeypatch.setattr(runs, "list_recent_reconciler_runs", lambda limit=10: listing)
    assert [r["name"] for r in runs.list_reconciler_runs_since(24, now=NOW)] == ["never-started", "garbled"]


def test_reads_enough_jobs_to_cover_a_window(monkeypatch):
    seen = []
    monkeypatch.setattr(runs, "list_recent_reconciler_runs", lambda limit=10: seen.append(limit) or [])
    assert runs.list_reconciler_runs_since(24, now=NOW) == []
    assert seen == [runs.RUNS_SCAN_LIMIT] and runs.RUNS_SCAN_LIMIT > 30


def test_against_the_kubernetes_listing(monkeypatch):
    from base.services import kube
    fake = FakeKube()
    monkeypatch.setattr(kube, "get_kube", lambda: fake)
    for name, created, start in (("r1", "2026-12-01T00:00:00Z", "2026-12-01T00:00:00Z"),
                                 ("r2", "2026-12-06T10:00:00Z", "2026-12-06T10:00:00Z")):
        fake.jobs[(NS, name)] = {"metadata": {"name": name, "creationTimestamp": created, "labels": dict(LABEL)},
                                 "status": {"succeeded": 1, "startTime": start, "completionTime": start}}
    assert [r["name"] for r in runs.list_reconciler_runs_since(24, now=NOW)] == ["r2"]


def test_unreadable_cluster_reads_as_no_runs(monkeypatch):
    from base.services import kube
    fake = FakeKube()
    fake.fail_with["list_jobs"] = RuntimeError("down")
    monkeypatch.setattr(kube, "get_kube", lambda: fake)
    assert runs.list_reconciler_runs_since(24, now=NOW) == []


def test_existing_listing_is_unchanged(monkeypatch):
    from base.services import kube
    fake = FakeKube()
    monkeypatch.setattr(kube, "get_kube", lambda: fake)
    fake.jobs[(NS, "r1")] = {"metadata": {"name": "r1", "creationTimestamp": "2026-01-01T00:00:00Z", "labels": dict(LABEL)},
                             "status": {"succeeded": 1, "startTime": "s", "completionTime": "c"}}
    assert runs.list_recent_reconciler_runs() == [
        {"name": "r1", "startTime": "s", "completionTime": "c", "outcome": "succeeded", "reason": ""}]
