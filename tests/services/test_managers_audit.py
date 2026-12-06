import json

from base.config.settings import RELEASE_NAMESPACE
from base.services import audit, managers

NS = RELEASE_NAMESPACE


def _put(fake, name, key, value):
    fake._store_configmap(NS, name, {key: value})


def test_read_managers_missing_configmap_is_none(fake_kube):
    assert managers.read_managers() is None


def test_read_managers_values(fake_kube):
    _put(fake_kube, managers.MANAGERS_CONFIGMAP_NAME, "managers.json", json.dumps(["a", "team:o/s"]))
    assert managers.read_managers() == ["a", "team:o/s"]


def test_read_managers_bad_content_is_none(fake_kube):
    for raw in ("", "not json", json.dumps({"a": 1})):
        _put(fake_kube, managers.MANAGERS_CONFIGMAP_NAME, "managers.json", raw)
        assert managers.read_managers() is None


def test_read_managers_api_error_is_none(fake_kube):
    fake_kube.fail_with["get_configmap"] = RuntimeError("forbidden")
    assert managers.read_managers() is None


def test_write_managers_sorts_dedupes_and_strips(fake_kube):
    managers.write_managers([" bob ", "alice", "bob", "  ", ""])
    cm = fake_kube.configmaps[(NS, managers.MANAGERS_CONFIGMAP_NAME)]
    assert json.loads(cm["data"]["managers.json"]) == ["alice", "bob"]
    assert managers.read_managers() == ["alice", "bob"]


def test_manager_entry_matches_plain_and_team(monkeypatch):
    monkeypatch.setattr(managers, "list_team_members", lambda org, slug: ["Alice"])
    assert managers.manager_entry_matches("Bob", {"bob"})
    assert managers.manager_entry_matches("team:o/s", {"alice"})
    assert not managers.manager_entry_matches("team:o", {"alice"})


def test_audit_append_creates_and_prepends(fake_kube):
    audit.append_audit("alice", "Added manager", "bob")
    audit.append_audit(None, "Removed manager", "bob")
    entries = audit.read_audit()
    assert [e["action"] for e in entries] == ["Removed manager", "Added manager"]
    assert entries[0]["who"] == "system" and entries[1]["who"] == "alice"
    assert set(entries[0]) == {"at", "who", "action", "target"}


def test_audit_cap(fake_kube, monkeypatch):
    monkeypatch.setattr(audit, "AUDIT_MAX_ENTRIES", 3)
    for i in range(5):
        audit.append_audit("a", f"act{i}", "t")
    assert [e["action"] for e in audit.read_audit()] == ["act4", "act3", "act2"]


def test_audit_retries_on_conflict_and_keeps_entry(fake_kube):
    audit.append_audit("a", "first", "t")
    fake_kube.conflicts_before_write = 2
    audit.append_audit("a", "second", "t")
    assert [e["action"] for e in audit.read_audit()] == ["second", "first"]
    assert fake_kube.calls.count("apply_configmap") == 3


def test_audit_gives_up_after_attempts_without_raising(fake_kube, capsys):
    audit.append_audit("a", "first", "t")
    fake_kube.conflicts_before_write = 99
    audit.append_audit("a", "never", "t")
    assert "audit write failed" in capsys.readouterr().out
    assert [e["action"] for e in audit.read_audit()] == ["first"]


def test_audit_write_failure_is_swallowed(fake_kube, capsys):
    fake_kube.fail_with["get_configmap"] = RuntimeError("boom")
    audit.append_audit("a", "x", "t")
    assert "audit write failed" in capsys.readouterr().out
    assert audit.read_audit() == []


def test_audit_disabled_without_name(fake_kube, monkeypatch):
    monkeypatch.setattr(audit, "AUDIT_CONFIGMAP_NAME", "")
    audit.append_audit("a", "x", "t")
    assert fake_kube.calls == [] and audit.read_audit() == []


def test_audit_corrupt_data_reads_empty(fake_kube):
    _put(fake_kube, audit.AUDIT_CONFIGMAP_NAME, "audit.json", "{broken")
    assert audit.read_audit() == []
    audit.append_audit("a", "x", "t")  # starts over rather than failing
    assert len(audit.read_audit()) == 1
