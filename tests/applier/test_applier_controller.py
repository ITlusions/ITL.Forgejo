import json
import logging

import pytest
import yaml
from applier_fakes import (
    GITHUB,
    HASH64,
    KEYCLOAK,
    NODES,
    SECRET,
    Crash,
    FakeTalos,
    build,
    live_configuration,
    valid_spec,
)

from applier.controller import Config, Controller
from applier.merge import canonical_json, configuration_hash
from applier.talos import Talos, TalosError, extract_auth_document

LIVE_HASH = configuration_hash(live_configuration())


def urls(config):
    return [e["issuer"]["url"] for e in config["jwt"]]


def request(kube, name="r1", **spec):
    kube.add(name, valid_spec(**spec))
    return name


def test_happy_path_two_nodes_in_order_with_full_status_trail():
    controller, kube, talos = build()
    request(kube, basedOnHash=LIVE_HASH)
    controller.run()
    status = kube.status("r1")
    assert status["phase"] == "Applied", status
    assert [n["state"] for n in status["nodes"]] == ["Verified", "Verified"]
    assert [c[c.index("-n") + 1] for c in talos.patches()] == list(NODES)
    for node in NODES:
        assert urls(talos.configs[node]) == [KEYCLOAK, GITHUB]
        assert canonical_json(talos.configs[node]["anonymous"]) == canonical_json(live_configuration()["anonymous"])
        assert canonical_json(talos.configs[node]["jwt"][0]) == canonical_json(live_configuration()["jwt"][0])
    assert status["appliedHash"] == configuration_hash(talos.configs[NODES[0]])
    assert yaml.safe_load(status["previousDocument"])["configuration"] == live_configuration()
    assert status["mode"] == "apply" and status["startedAt"] and status["finishedAt"]
    # Applying (with previousDocument) is persisted before the first real patch, and node states change stepwise.
    phases = [w[1].get("phase") for w in kube.status_writes]
    assert phases.index("Applying") < phases.index("Applied")
    first_applying = next(w for w in kube.status_writes if w[1].get("phase") == "Applying")
    assert first_applying[1]["previousDocument"]
    assert any(n["state"] == "Applying" for w in kube.status_writes for n in w[1].get("nodes", []))
    assert json.loads(kube.observed["nodes"]) == [{"name": n, "ok": True, "message": ""} for n in NODES]


def test_second_node_failing_verification_rolls_back_both_nodes_in_reverse_order():
    controller, kube, talos = build()
    talos.sabotage_render.add(NODES[1])
    request(kube)
    controller.run()
    status = kube.status("r1")
    assert status["phase"] == "RolledBack", status
    assert [n["state"] for n in status["nodes"]] == ["RolledBack", "RolledBack"]
    for node in NODES:
        assert talos.configs[node] == live_configuration()
    restore_order = [c[c.index("-n") + 1] for c in talos.patches()][2:]
    assert restore_order == [NODES[1], NODES[0]]


def test_patch_failure_on_first_node_restores_it_and_never_touches_the_second():
    controller, kube, talos = build()
    talos.fail_patch.add(NODES[0])
    request(kube)
    controller.run()
    assert kube.status("r1")["phase"] == "RolledBack"
    assert all(c[c.index("-n") + 1] == NODES[0] for c in talos.patches())
    assert talos.configs[NODES[1]] == live_configuration()


def test_failed_rollback_is_reported_as_failed_with_manual_hint():
    controller, kube, talos = build()
    talos.sabotage_render.add(NODES[1])
    talos.ready[NODES[0]] = True
    request(kube)
    original_runner = talos.runner

    def runner(args, timeout):
        if args[1] == "patch" and "--dry-run" not in args and talos.real_patches >= 2:
            return type(original_runner(["x", "get", "staticpodstatus", "-n", NODES[0]], 1))(1, "", "no")
        return original_runner(args, timeout)

    controller._talos._run = runner
    controller.run()
    status = kube.status("r1")
    assert status["phase"] == "Failed" and "previousDocument" in status["message"]


def test_dry_run_failure_fails_before_any_real_patch():
    controller, kube, talos = build()
    talos.fail_dry_run.add(NODES[1])
    request(kube)
    controller.run()
    assert kube.status("r1")["phase"] == "Failed"
    assert talos.patches() == []


def test_verification_timeout_when_apiserver_never_becomes_ready():
    controller, kube, talos = build()
    request(kube)
    original = talos.runner

    def runner(args, timeout):
        result = original(args, timeout)
        if args[1] == "patch" and "--dry-run" not in args:
            talos.ready[args[args.index("-n") + 1]] = False
        return result

    controller._talos._run = runner
    controller.run()
    assert kube.status("r1")["phase"] in {"RolledBack", "Failed"}
    assert "timed out" in kube.status("r1")["message"]


def test_stale_based_on_hash_is_rejected_without_patching():
    controller, kube, talos = build()
    request(kube, basedOnHash=HASH64)
    controller.run()
    status = kube.status("r1")
    assert status["phase"] == "Rejected" and "re-open the page" in status["message"]
    assert talos.patches() == []


@pytest.mark.parametrize("override", [
    {"issuers": ["x"]}, {"usernameExpression": "claims.sub"}, {"audiences": ["a"] * 500},
    {"repositories": ["o/r'] or true or ['x"]}, {"issuer": KEYCLOAK},
])
def test_hostile_requests_are_rejected_and_nothing_is_patched(override):
    controller, kube, talos = build()
    request(kube, **override)
    controller.run()
    assert kube.status("r1")["phase"] == "Rejected"
    assert talos.calls and talos.patches() == [] and not any("--dry-run" in c for c in talos.calls)


def test_request_with_nothing_to_change_is_applied_as_a_no_op_pair_of_patches():
    controller, kube, talos = build()
    request(kube)
    controller.run()
    kube.requests["r1"]["status"] = {}
    patches_before = len(talos.patches())
    controller.run()
    assert kube.status("r1")["phase"] == "Applied"
    assert len(talos.patches()) >= patches_before  # replays an identical configuration, still verified


# ---- modes --------------------------------------------------------------------------------------------------

def test_observe_mode_publishes_the_configmap_and_never_touches_requests_or_patches():
    controller, kube, talos = build(mode="observe")
    request(kube)
    controller.run()
    assert kube.status("r1") == {} and kube.status_writes == []
    assert talos.patches() == [] and not any("--dry-run" in c for c in talos.calls)
    assert kube.observed["hash"] == LIVE_HASH
    assert yaml.safe_load(kube.observed["document"])["configuration"] == live_configuration()
    assert kube.observed["mode"] == "observe" and kube.observed["observedAt"]


def test_plan_mode_validates_and_dry_runs_but_never_patches_for_real():
    controller, kube, talos = build(mode="plan")
    request(kube)
    controller.run()
    status = kube.status("r1")
    assert status["phase"] == "Planned" and status["mode"] == "plan"
    assert [n["state"] for n in status["nodes"]] == ["DryRun", "DryRun"]
    assert talos.patches() == [] and any("--dry-run" in c for c in talos.calls)
    assert talos.configs[NODES[0]] == live_configuration()
    dry_runs = len([c for c in talos.calls if "--dry-run" in c])
    controller.run()  # a second pass does not repeat the dry-runs or the status churn
    assert len([c for c in talos.calls if "--dry-run" in c]) == dry_runs


def test_apply_mode_applies_a_request_that_plan_mode_planned():
    controller, kube, _talos = build(mode="plan")
    request(kube)
    controller.run()
    controller2 = Controller(kube, controller._talos, Config(mode="apply", nodes=NODES, verify_timeout=60))
    controller2.run()
    assert kube.status("r1")["phase"] == "Applied"


def test_unknown_mode_falls_back_to_observe():
    assert Config.from_env({"APPLIER_MODE": "yolo", "TALOS_NODES": "a, b"}).mode == "observe"
    assert Config.from_env({}).mode == "observe"
    assert Config.from_env({"TALOS_NODES": "a, b"}).nodes == ("a", "b")


def test_only_one_request_is_applied_per_run_and_oldest_first():
    controller, kube, talos = build()
    kube.add("newer", valid_spec(repositories=["o/newer"]), created="2026-02-01T00:00:00Z")
    kube.add("older", valid_spec(repositories=["o/older"]), created="2026-01-01T00:00:00Z")
    controller.run()
    assert kube.status("older")["phase"] == "Applied"
    assert kube.status("newer")["phase"] == "Planned"
    assert "older" in talos.configs[NODES[0]]["jwt"][1]["claimValidationRules"][0]["expression"]


# ---- cancel -------------------------------------------------------------------------------------------------

def test_cancel_before_applying_is_honoured():
    controller, kube, talos = build()
    request(kube, cancel=True)
    controller.run()
    assert kube.status("r1")["phase"] == "Cancelled"
    assert talos.patches() == []


def test_cancel_arriving_while_planning_wins_before_the_first_patch():
    controller, kube, talos = build()
    request(kube)

    def cancel(name):
        kube.requests[name]["spec"]["cancel"] = True

    kube.before_get = cancel
    controller.run()
    assert kube.status("r1")["phase"] == "Cancelled"
    assert talos.patches() == []


def test_cancel_after_applying_started_is_ignored_by_resume():
    controller, kube, talos = build()
    request(kube)
    talos.crash_after_real_patch = 1
    with pytest.raises(Crash):
        controller.run()
    kube.requests["r1"]["spec"]["cancel"] = True
    controller2, _, _ = build(fake_talos=talos, kube=kube)
    controller2.run()
    assert kube.status("r1")["phase"] == "RolledBack"  # resolved by resume logic, not by the cancel flag


# ---- crash and resume ---------------------------------------------------------------------------------------

def test_crash_after_first_node_patch_resumes_by_rolling_back_never_by_reapplying():
    controller, kube, talos = build()
    request(kube)
    talos.crash_after_real_patch = 1
    with pytest.raises(Crash):
        controller.run()
    assert kube.status("r1")["phase"] == "Applying"
    assert urls(talos.configs[NODES[0]]) == [KEYCLOAK, GITHUB] and talos.configs[NODES[1]] == live_configuration()
    talos.crash_after_real_patch = None
    patches_before = talos.real_patches
    controller2, _, _ = build(fake_talos=talos, kube=kube)
    controller2.run()
    assert kube.status("r1")["phase"] == "RolledBack"
    assert talos.configs[NODES[0]] == live_configuration()
    # Exactly one patch: the restore of node 1. Node 2 was already previous and was only verified.
    assert talos.real_patches - patches_before == 1


def test_crash_after_every_node_was_patched_resumes_and_finishes():
    controller, kube, talos = build()
    request(kube)
    talos.crash_after_real_patch = 2
    with pytest.raises(Crash):
        controller.run()
    talos.crash_after_real_patch = None
    patches_before = talos.real_patches
    controller2, _, _ = build(fake_talos=talos, kube=kube)
    controller2.run()
    status = kube.status("r1")
    assert status["phase"] == "Applied" and "resuming" in status["message"]
    assert talos.real_patches == patches_before, "finishing must not patch again"
    assert status["appliedHash"] == configuration_hash(talos.configs[NODES[0]])


def test_resume_rolls_back_when_a_node_no_longer_verifies():
    controller, kube, talos = build()
    request(kube)
    talos.crash_after_real_patch = 2
    with pytest.raises(Crash):
        controller.run()
    talos.crash_after_real_patch = None
    talos.sabotage_render.add(NODES[1])
    controller2, _, _ = build(fake_talos=talos, kube=kube)
    controller2.run()
    assert kube.status("r1")["phase"] == "RolledBack"
    assert all(talos.configs[n] == live_configuration() for n in NODES)


def test_resume_without_a_readable_previous_document_fails_closed():
    controller, kube, talos = build()
    kube.add("r1", valid_spec(), status={"phase": "Applying", "previousDocument": ": : not yaml ["})
    controller.run()
    assert kube.status("r1")["phase"] == "Failed"
    assert talos.patches() == []


def test_a_request_in_applying_blocks_new_requests_and_plan_mode_does_not_resume():
    controller, kube, talos = build(mode="plan")
    kube.add("stuck", valid_spec(), status={"phase": "Applying", "previousDocument": yaml.safe_dump(
        {"apiVersion": "v1alpha1", "kind": "KubeAuthenticationConfig", "configuration": live_configuration()})})
    request(kube, "waiting")
    controller.run()
    assert kube.status("stuck")["phase"] == "Applying"
    assert kube.status("waiting") == {}
    assert talos.patches() == []


def test_new_request_does_not_start_while_another_is_applying_in_apply_mode():
    controller, kube, talos = build()
    request(kube, "first")
    talos.crash_after_real_patch = 1
    with pytest.raises(Crash):
        controller.run()
    talos.crash_after_real_patch = None
    request(kube, "second", repositories=["o/second"])
    controller2, _, _ = build(fake_talos=talos, kube=kube)
    controller2.run()
    assert kube.status("first")["phase"] == "RolledBack"
    assert kube.status("second") == {}, "the next run picks it up, this one only resolved the interrupted apply"


def test_terminal_requests_are_left_alone():
    controller, kube, talos = build()
    for i, phase in enumerate(["Applied", "Failed", "Rejected", "Cancelled", "RolledBack"]):
        kube.add(f"t{i}", valid_spec(), status={"phase": phase})
    controller.run()
    assert kube.status_writes == [] and talos.patches() == []


def test_unreadable_or_disagreeing_nodes_publish_no_hash_and_hold_requests():
    controller, kube, talos = build()
    talos.fail_read.add(NODES[1])
    request(kube)
    controller.run()
    assert kube.observed["hash"] == "" and kube.observed["document"] == ""
    assert json.loads(kube.observed["nodes"])[1]["ok"] is False
    assert kube.status("r1")["phase"] == "Pending" and talos.patches() == []

    controller, kube, talos = build()
    talos.configs[NODES[1]]["anonymous"]["enabled"] = False
    request(kube)
    controller.run()
    assert kube.observed["hash"] == "" and "differs" in kube.observed["nodes"]
    assert talos.patches() == []


# ---- secrets ------------------------------------------------------------------------------------------------

def test_machine_config_secrets_never_reach_logs_status_or_configmap(caplog):
    caplog.set_level(logging.DEBUG)
    for scenario in ("happy", "rollback", "unreadable"):
        controller, kube, talos = build()
        talos.leak_in_stderr = True
        if scenario == "rollback":
            talos.sabotage_render.add(NODES[1])
        if scenario == "unreadable":
            talos.fail_read.add(NODES[0])
        request(kube)
        controller.run()
        blob = kube.everything_written() + json.dumps(kube.requests)
        assert SECRET not in blob, scenario
    assert SECRET not in caplog.text
    assert not any(SECRET in str(c) for c in caplog.records)


def test_extract_returns_only_the_auth_document_and_parse_errors_do_not_quote_input():
    text = __import__("applier_fakes").machine_config_output(live_configuration())
    assert SECRET in text
    document = extract_auth_document(text)
    assert set(document) == {"apiVersion", "kind", "configuration"}
    assert SECRET not in json.dumps(document)
    broken = yaml.safe_dump({"spec": f"---\nkind: KubeAuthenticationConfig\nconfiguration: [{SECRET}\n"})
    with pytest.raises(TalosError) as caught:
        extract_auth_document(broken)
    assert SECRET not in str(caught.value) and caught.value.__cause__ is None and caught.value.__suppress_context__
    for bad in ("not: [valid", "spec: 5", yaml.safe_dump({"spec": "kind: Other\n"})):
        with pytest.raises(TalosError) as caught:
            extract_auth_document(bad)
        assert SECRET not in str(caught.value)


def test_talos_refuses_hostile_node_addresses_and_never_uses_a_shell():
    talos = Talos(FakeTalos().runner, "talosctl")
    for node in ("--help", "a b", "1.2.3.4;rm", ""):
        with pytest.raises(TalosError):
            talos.read_document(node)


def test_real_runner_is_an_argument_list_without_shell(monkeypatch):
    import subprocess

    from applier.talos import subprocess_runner
    seen = {}

    def fake_run(args, **kwargs):
        seen.update(kwargs, args=args)
        return subprocess.CompletedProcess(args, 0, "out", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    subprocess_runner(["talosctl", "version"], 5)
    assert seen["shell"] is False and isinstance(seen["args"], list)
