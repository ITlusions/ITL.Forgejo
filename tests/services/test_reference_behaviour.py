"""The client-based services keep returning what the earlier kubectl-based implementation returned.

Large structures are compared with references stored in tests/snapshots/services.json, the rest are explicit.
"""

import json

from snapshots import Snapshots

from base.config.settings import CR_NAMESPACE as NS
from base.services import audit, ciintegrations, managers, runs
from services.test_ciintegrations import _cr
from services.test_runs import _world

snap = Snapshots("services")


def test_list_and_get_ciintegrations(fake_kube):
    fake = fake_kube
    fake.custom[(NS, "a-ci")] = _cr("a-ci", repoNames=["x"], teamName="t")
    fake.custom[(NS, "b-ci")] = _cr("b-ci")
    fake.custom[(NS, "b-ci")]["metadata"]["annotations"] = {"ci.itl.io/delete-requested": "true"}
    snap.check(ciintegrations.list_ciintegrations())
    snap.check(ciintegrations.get_ciintegration(NS, "a-ci"))
    assert ciintegrations.get_ciintegration(NS, "zz") is None
    snap.check(ciintegrations.get_ciintegration(NS, "zz"))
    assert ciintegrations.ciintegration_exists("a-ci") is True
    snap.check(ciintegrations.ciintegration_exists("a-ci"))
    assert ciintegrations.ciintegration_exists("zz") is False
    snap.check(ciintegrations.ciintegration_exists("zz"))


def test_runs_listing_and_details(fake_kube):
    _world(fake_kube)
    snap.check(runs.list_recent_reconciler_runs())
    snap.check(runs.list_recent_reconciler_runs(2))
    for name in ("r1", "r2", "r3", "other", "missing"):
        snap.check(runs.get_reconciler_run(name))


def test_run_deletion_rules(fake_kube):
    _world(fake_kube)
    names = ["r1", "r2", "r3", "other", "missing"]
    result = runs.delete_reconciler_runs(names)
    assert result == (["r1", "r2"], ["r3", "other", "missing"])
    snap.check([list(part) for part in result])
    assert fake_kube.deleted_jobs == ["r1", "r2"]
    snap.check(fake_kube.deleted_jobs)


def test_managers_and_audit_reads(fake_kube):
    assert managers.read_managers() is None
    snap.check(managers.read_managers())
    fake_kube._store_configmap(NS, managers.MANAGERS_CONFIGMAP_NAME, {"managers.json": json.dumps(["a", "b"])})
    assert managers.read_managers() == ["a", "b"]
    snap.check(managers.read_managers())
    assert audit.read_audit() == []
    snap.check(audit.read_audit())
    fake_kube._store_configmap(NS, audit.AUDIT_CONFIGMAP_NAME, {"audit.json": json.dumps([{"who": "x"}])})
    assert audit.read_audit() == [{"who": "x"}]
    snap.check(audit.read_audit())
