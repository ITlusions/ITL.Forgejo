"""The new client-based services must return what the legacy kubectl-based functions return.

The legacy module is run against a stubbed `subprocess.run` that answers kubectl commands from
the same in-memory world the fake KubeClient serves.
"""

import importlib.util
import json
import subprocess

import legacy
import pytest

from base.config.settings import CR_NAMESPACE as NS
from base.services import audit, ciintegrations, managers, runs
from services.test_ciintegrations import _cr
from services.test_runs import _world


class FakeKubectl:
    """Answers the kubectl invocations the legacy functions make."""

    def __init__(self, fake):
        self.fake = fake
        self.deleted = []

    def __call__(self, args, capture_output=True, text=True, input=None, timeout=None):
        assert args[0] == "kubectl", args
        verb, kind = args[1], args[2]
        f = self.fake
        selector = args[args.index("-l") + 1] if "-l" in args else None

        def done(out="", code=0, err=""):
            return subprocess.CompletedProcess(args, code, out, err)

        if verb == "get" and kind == "ciintegration":
            if len(args) > 3 and not args[3].startswith("-"):
                cr = f.get_custom_object("", "", "", NS if "-n" not in args else args[args.index("-n") + 1], args[3])
                return done(json.dumps(cr)) if cr else done(code=1, err="NotFound")
            return done(json.dumps({"items": f.list_custom_objects("", "", "", NS)}))
        if verb == "get" and kind == "configmap":
            cm = f.get_configmap(NS, args[3])
            if cm is None:
                return done(code=1, err="NotFound")
            key = args[-1].split("{.data.")[1].rstrip("}").replace("\\.", ".")
            return done(cm["data"].get(key, ""))
        if verb == "get" and kind == "jobs":
            return done(json.dumps({"items": f.list_jobs(NS, selector)}))
        if verb == "get" and kind == "job":
            job = f.get_job(NS, args[3])
            return done(json.dumps(job)) if job else done(code=1, err="NotFound")
        if verb == "get" and kind == "pods":
            return done(json.dumps({"items": f.list_pods(NS, selector)}))
        if verb == "logs":
            result = f.logs.get(args[2], "")
            return done(code=1, err=str(result)) if isinstance(result, Exception) else done(result)
        if verb == "delete" and kind == "job":
            self.deleted.append(args[3])
            return done()
        raise AssertionError(f"unexpected kubectl call {args}")


@pytest.fixture
def both(fake_kube, monkeypatch):
    # A private copy: golden tests in other areas stub functions on the shared legacy module.
    spec = importlib.util.spec_from_file_location("legacy_receiver_services_parity", legacy.LEGACY_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    kubectl = FakeKubectl(fake_kube)
    monkeypatch.setattr(module.subprocess, "run", kubectl)
    return module, kubectl, fake_kube


def test_list_and_get_ciintegrations(both):
    module, _, fake = both
    fake.custom[(NS, "a-ci")] = _cr("a-ci", repoNames=["x"], teamName="t")
    fake.custom[(NS, "b-ci")] = _cr("b-ci")
    fake.custom[(NS, "b-ci")]["metadata"]["annotations"] = {"ci.itl.io/delete-requested": "true"}
    assert ciintegrations.list_ciintegrations() == module.list_ciintegrations()
    assert ciintegrations.get_ciintegration(NS, "a-ci") == module.get_ciintegration(NS, "a-ci")
    assert ciintegrations.get_ciintegration(NS, "zz") == module.get_ciintegration(NS, "zz") is None
    assert ciintegrations.ciintegration_exists("a-ci") == module.ciintegration_exists("a-ci") is True
    assert ciintegrations.ciintegration_exists("zz") == module.ciintegration_exists("zz") is False


def test_runs_listing_and_details(both):
    module, _, fake = both
    _world(fake)
    assert runs.list_recent_reconciler_runs() == module.list_recent_reconciler_runs()
    assert runs.list_recent_reconciler_runs(2) == module.list_recent_reconciler_runs(2)
    for name in ("r1", "r2", "r3", "other", "missing"):
        assert runs.get_reconciler_run(name) == module.get_reconciler_run(name), name


def test_run_deletion_rules(both):
    module, kubectl, fake = both
    _world(fake)
    names = ["r1", "r2", "r3", "other", "missing"]
    # Legacy first: the fake client really removes Jobs, the stubbed kubectl only records them.
    legacy_result = module.delete_reconciler_runs(names)
    new_result = runs.delete_reconciler_runs(names)
    assert new_result == legacy_result == (["r1", "r2"], ["r3", "other", "missing"])
    assert kubectl.deleted == fake.deleted_jobs == ["r1", "r2"]


def test_managers_and_audit_reads(both):
    module, _, fake = both
    assert managers.read_managers() == module.read_managers() is None
    fake._store_configmap(NS, managers.MANAGERS_CONFIGMAP_NAME, {"managers.json": json.dumps(["a", "b"])})
    assert managers.read_managers() == module.read_managers() == ["a", "b"]
    assert audit.read_audit() == module.read_audit() == []
    fake._store_configmap(NS, audit.AUDIT_CONFIGMAP_NAME, {"audit.json": json.dumps([{"who": "x"}])})
    assert audit.read_audit() == module.read_audit() == [{"who": "x"}]
