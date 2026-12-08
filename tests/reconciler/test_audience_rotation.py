"""Audiences kept in the CR status, and automatic rotation when the repo scope of a github-oidc integration changes.

The reconciler script reads its settings and mounted secrets at import, so it is loaded with those faked
(same approach as test_audience_variables.py). kubectl, the Forgejo CLI and `gh` are in-memory fakes.
"""

import builtins
import importlib.util
import io
import json
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

SCRIPT = (
    Path(__file__).resolve().parents[2]
    / "charts" / "itl-forgejo" / "scripts" / "ci-integrations" / "crd-path" / "reconcile_ci_integrations.py"
)
ENV = {
    "CR_NAMESPACE": "forgejo", "FORGEJO_NAMESPACE": "forgejo", "FORGEJO_RELEASE_NAME": "forgejo",
    "KEYCLOAK_NAMESPACE": "keycloak", "KEYCLOAK_CR_NAME": "kc", "KEYCLOAK_REALM": "realm",
    "KEYCLOAK_URL": "https://sts.example.test", "ADMIN_SECRET_NAME": "admin",
    "GITHUB_TOKEN_SECRET_NAME": "gh-token",
}
CR = "itl-website-ci"
WRITE_CM = f"ciintegration-{CR}-oidc-audience"
READ_CM = f"ciintegration-{CR}-read-oidc-audience"
V_WRITE, V_READ = "FORGEJO_OIDC_AUDIENCE", "FORGEJO_OIDC_READ_AUDIENCE"


@pytest.fixture
def rec(monkeypatch):
    for key, value in ENV.items():
        monkeypatch.setenv(key, value)
    real_open = builtins.open
    monkeypatch.setattr(builtins, "open", lambda path, *a, **k: io.StringIO("x")
                        if str(path).startswith("/var/run/secrets/") else real_open(path, *a, **k))
    spec = importlib.util.spec_from_file_location("audience_rotation_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(builtins, "open", real_open)
    monkeypatch.setattr(module, "read_secret_key", lambda name, namespace, key: "ghp_fake_token")
    monkeypatch.setattr(module, "ensure_gh", lambda: None)
    return module


def merge_patch(target, patch):
    for key, value in patch.items():
        if value is None:
            target.pop(key, None)
        elif isinstance(value, dict):
            merge_patch(target.setdefault(key, {}), value)
        else:
            target[key] = value


class World:
    """kubectl (ConfigMaps and the CR status), the Forgejo CLI and GitHub variables, all in memory."""

    def __init__(self, rec, monkeypatch):
        self.rec = rec
        self.configmaps = {}
        self.status = {}
        self.created = []          # (client_id-ish kind, audience)
        self.status_patches = []
        self.variables = {}
        self.fail_set_values = set()   # `gh variable set` fails when it would write one of these values
        self.fail_all_sets = None
        monkeypatch.setattr(rec, "kubectl", self.kubectl)
        monkeypatch.setattr(rec, "_exists", lambda kind, name, namespace: name in self.configmaps)
        monkeypatch.setattr(rec, "forgejo_exec", self.forgejo_exec)
        monkeypatch.setattr(rec, "ensure_bot_account", lambda username: "bot ok")
        monkeypatch.setattr(rec, "ensure_repo_access", lambda spec, username: ["access ok"])
        monkeypatch.setattr(rec.subprocess, "run", self.gh)

    # kubectl
    def kubectl(self, *args, input=None):
        if args[:2] in (("create", "-f"), ("replace", "-f")):
            manifest = json.loads(input)
            self.configmaps[manifest["metadata"]["name"]] = dict(manifest["data"])
            return ""
        if args[:2] == ("create", "configmap"):
            self.configmaps[args[2]] = dict(a[len("--from-literal="):].split("=", 1)
                                            for a in args if a.startswith("--from-literal="))
            return ""
        if args[:2] == ("get", "configmap"):
            return json.dumps({"data": self.configmaps[args[2]]})
        if args[:2] == ("patch", "ciintegration"):
            patch = json.loads(args[args.index("-p") + 1])["status"]
            self.status_patches.append(patch)
            merge_patch(self.status, patch)
            return ""
        raise AssertionError(args)

    # Forgejo CLI
    def forgejo_exec(self, *args):
        kind = "read" if "read:package" in args else "write"
        audience = f"u:28:{kind}-{len(self.created) + 1}"
        self.created.append((kind, audience))
        return json.dumps({"audience": audience})

    # gh
    def gh(self, command, **kwargs):
        assert command[:2] == ["gh", "variable"], command
        verb, name, repo = command[2], command[3], command[command.index("--repo") + 1]
        if verb == "get":
            if (repo, name) not in self.variables:
                return subprocess.CompletedProcess(command, 1, "", "variable was not found")
            return subprocess.CompletedProcess(command, 0, self.variables[(repo, name)] + "\n", "")
        value = command[command.index("--body") + 1]
        if self.fail_all_sets or value in self.fail_set_values:
            return subprocess.CompletedProcess(command, 1, "", self.fail_all_sets or "HTTP 403: Resource not accessible by integration")
        self.variables[(repo, name)] = value
        return subprocess.CompletedProcess(command, 0, "", "")

    # helpers
    def spec(self, repo_list=("ITL.Website",), **overrides):
        values = {
            "client_id": CR, "username": f"{CR}-bot", "org": "ITlusions", "team": "ci-publishers",
            "access_level": "read", "scope": "write:package", "repo_provider": "github", "repo_org": "ITlusions",
            "repo_name": None, "repo_names": list(repo_list), "skip_read_access": False, "configure_github": True,
            "configure_forgejo": False, "signed_jwt_cert_secret_name": None, "signed_jwt_cert_secret_key": "tls.crt",
            "cr_name": CR, "status_audiences": json.loads(json.dumps(self.status.get("audiences"))) if self.status.get("audiences") else None,
        }
        values.update(overrides)
        return self.rec.IntegrationSpec(**values)

    def pass_(self, repo_list=("ITL.Website",), **overrides):
        return self.rec.GithubOidcStrategy().provision(self.spec(repo_list, **overrides))

    def var(self, repo, name):
        return self.variables.get((f"ITlusions/{repo}", name))


@pytest.fixture
def world(rec, monkeypatch):
    return World(rec, monkeypatch)


# --- first creation -----------------------------------------------------------------------------

def test_a_new_integration_records_both_audiences_in_the_status(world):
    steps, audience, read_audience = world.pass_()
    audiences = world.status["audiences"]
    assert audiences["write"]["value"] == audience == "u:28:write-1"
    assert audiences["read"]["value"] == read_audience == "u:28:read-2"
    assert audiences["write"]["source"] == "created"
    assert audiences["write"]["inputs"]["claimRules"] == world.rec._claim_rules_signature(
        [("--claim-in", "repository=ITlusions/ITL.Website")])
    # the variables follow in the same pass
    assert world.var("ITL.Website", V_WRITE) == audience and world.var("ITL.Website", V_READ) == read_audience


def test_the_status_is_the_only_store_no_configmap_is_read_or_written(world):
    world.pass_()
    world.pass_(("ITL.Website", "Other"))
    assert world.configmaps == {}


def test_a_steady_state_pass_changes_nothing(world):
    world.pass_()
    created = list(world.created)
    audience_patches = [p for p in world.status_patches if "audiences" in p]
    world.pass_()
    assert world.created == created
    assert [p for p in world.status_patches if "audiences" in p] == audience_patches   # only the delivery check is recorded


def test_a_recreated_cr_without_status_gets_a_new_integration_even_if_an_old_configmap_exists(world):
    world.configmaps[WRITE_CM] = {"audience": "u:25:obsolete"}     # a leftover of the old flow is ignored
    _, audience, _ = world.pass_()
    assert audience == "u:28:write-1"


def test_a_record_without_inputs_cannot_be_verified_and_is_rotated_once(world):
    world.status["audiences"] = {"write": {"value": "u:25:w"}, "read": {"value": "u:25:r"}}
    steps, audience, read_audience = world.pass_(("ITL.Website", "Other"))
    assert audience == "u:28:write-1" and read_audience == "u:28:read-2"
    assert world.status["audiences"]["previous"]["write"]["value"] == "u:25:w"
    assert any("inputs (not recorded)" in s for s in steps)
    created = list(world.created)
    world.pass_(("ITL.Website", "Other"))                                     # stable from then on
    assert world.created == created


def test_a_status_with_the_old_claim_hash_but_no_inputs_is_not_trusted(world):
    world.status["audiences"] = {"write": {"value": "u:25:w", "claimHash": "abc"}, "read": {"value": "u:25:r", "claimHash": "abc"}}
    steps, *_ = world.pass_(("ITL.Website",))
    assert any("inputs (not recorded)" in s for s in steps)


# --- rotation -----------------------------------------------------------------------------------

def rotate_setup(world):
    world.pass_(("ITL.Website",))
    return world.status["audiences"]["write"]["value"], world.status["audiences"]["read"]["value"]


def test_a_scope_change_rotates_both_audiences_and_updates_every_repo(world):
    old_write, old_read = rotate_setup(world)
    steps, audience, read_audience = world.pass_(("ITL.Website", "ITL.Accelerator"))
    assert audience not in (old_write, old_read) and read_audience != old_read
    for repo in ("ITL.Website", "ITL.Accelerator"):
        assert world.var(repo, V_WRITE) == audience and world.var(repo, V_READ) == read_audience
    audiences = world.status["audiences"]
    assert audiences["write"]["value"] == audience and audiences["write"]["source"] == "rotated: claimRules changed"
    assert audiences["previous"]["write"]["value"] == old_write and audiences["previous"]["read"]["value"] == old_read
    assert datetime.fromisoformat(audiences["previous"]["write"]["retireAfter"]) > datetime.now(timezone.utc)
    assert any("rotated the write audience" in s for s in steps)


def test_every_input_of_the_integration_is_recorded(world):
    world.pass_()
    recorded = world.status["audiences"]["write"]["inputs"]
    assert recorded == {"username": f"{CR}-bot", "integration": CR, "scope": "write:package",
                        "issuer": "https://token.actions.githubusercontent.com",
                        "claimRules": world.rec._claim_rules_signature([("--claim-in", "repository=ITlusions/ITL.Website")])}
    assert world.status["audiences"]["read"]["inputs"]["scope"] == "read:package"


def test_a_changed_token_scope_rotates_the_write_audience_only(world):
    old_write, old_read = rotate_setup(world)
    steps, audience, read_audience = world.pass_(("ITL.Website",), scope="write:package,read:package")
    assert audience != old_write and read_audience == old_read              # the read integration is unaffected
    assert any("scope changed" in s and "rotated the write audience" in s for s in steps)
    assert world.status["audiences"]["write"]["inputs"]["scope"] == "write:package,read:package"
    assert world.var("ITL.Website", V_WRITE) == audience


def test_a_changed_bot_user_rotates_both_audiences(world):
    old_write, old_read = rotate_setup(world)
    _, audience, read_audience = world.pass_(("ITL.Website",), username=f"{CR}-bot-2")
    assert audience != old_write and read_audience != old_read


def test_the_rotation_message_names_what_changed(world):
    rotate_setup(world)
    steps, *_ = world.pass_(("ITL.Website", "ITL.Accelerator"), scope="write:package,read:package")
    message = " ".join(steps)
    assert "claimRules, scope changed" in message


def test_a_future_input_takes_part_without_further_code(world, rec, monkeypatch):
    rotate_setup(world)
    original = rec._integration_inputs
    monkeypatch.setattr(rec, "_integration_inputs", lambda *a, **k: {**original(*a, **k), "extra": "new"})
    steps, audience, _ = world.pass_(("ITL.Website",))
    assert any("extra changed" in s for s in steps)


def test_the_new_integration_is_created_for_the_new_scope(world):
    rotate_setup(world)
    world.pass_(("ITL.Website", "ITL.Accelerator"))
    assert world.status["audiences"]["write"]["inputs"]["claimRules"] == world.rec._claim_rules_signature(
        [("--claim-in", "repository=ITlusions/ITL.Website,ITlusions/ITL.Accelerator")])


def test_after_a_rotation_the_next_pass_is_quiet(world):
    rotate_setup(world)
    world.pass_(("ITL.Website", "ITL.Accelerator"))
    created = list(world.created)
    world.pass_(("ITL.Website", "ITL.Accelerator"))
    assert world.created == created


def test_nothing_changes_when_the_github_variables_cannot_be_written(world):
    old_write, old_read = rotate_setup(world)
    created, status = list(world.created), json.dumps(world.status, sort_keys=True)
    world.fail_all_sets = "HTTP 403: Resource not accessible by integration"
    with pytest.raises(RuntimeError, match="403"):
        world.pass_(("ITL.Website", "ITL.Accelerator"))
    assert world.created == created                        # no new Authorized Integration
    assert json.dumps(world.status, sort_keys=True) == status
    assert world.status["audiences"]["write"]["value"] == old_write


def test_a_failure_after_the_rotation_does_not_rotate_again(world):
    rotate_setup(world)
    # preflight passes (it rewrites the current values), but delivering the NEW write audience fails
    world.fail_set_values = {"u:28:write-3"}
    with pytest.raises(RuntimeError, match="403"):
        world.pass_(("ITL.Website", "ITL.Accelerator"))
    created = list(world.created)
    assert world.status["audiences"]["write"]["value"] == "u:28:write-3"   # recorded before the variables step
    world.fail_set_values = set()
    world.pass_(("ITL.Website", "ITL.Accelerator"))                        # the retry only delivers
    assert world.created == created
    assert world.var("ITL.Accelerator", V_WRITE) == "u:28:write-3"


def test_each_pass_recomputes_the_scope_from_the_spec(world):
    rotate_setup(world)
    world.pass_(("ITL.Website", "ITL.Accelerator"))
    world.pass_(("ITL.Website",))                      # shrinking the scope is a scope change too
    assert len(world.created) == 6                     # 2 initial + 2 grow + 2 shrink


# --- the order of repositories is not a change ---------------------------------------------------

def test_reordering_the_repositories_does_not_rotate(world):
    world.pass_(("ITL.Website", "ITL.Accelerator"))
    created, audience = list(world.created), world.status["audiences"]["write"]["value"]
    world.pass_(("ITL.Accelerator", "ITL.Website"))              # the portal sorts, Helm keeps the values order
    assert world.created == created and world.status["audiences"]["write"]["value"] == audience


def test_a_record_stored_in_another_order_is_not_a_change(world, rec):
    inputs = rec._integration_inputs("bot", "ci", "write:package", "https://i",
                                     [("--claim-in", "repository=O/b,O/a")])
    stored = {**inputs, "claimRules": '[["--claim-in", "repository=O/b,O/a"]]'}     # as an older pass recorded it
    assert rec._changed_inputs({"inputs": stored}, inputs) == []


def test_a_different_repository_set_is_still_a_change(world, rec):
    before = rec._integration_inputs("bot", "ci", "write:package", "https://i", [("--claim-in", "repository=O/a,O/b")])
    after = rec._integration_inputs("bot", "ci", "write:package", "https://i", [("--claim-in", "repository=O/a,O/c")])
    assert rec._changed_inputs({"inputs": before}, after) == ["claimRules"]


# --- what the portal shows: status.delivery -----------------------------------------------------

def test_the_delivery_per_repo_is_recorded_in_the_status(world):
    world.pass_(("ITL.Website", "ITL.Accelerator"))
    delivery = world.status["delivery"]
    assert {r["repo"]: r["state"] for r in delivery["repos"]} == {
        "ITlusions/ITL.Website": "updated", "ITlusions/ITL.Accelerator": "updated"}
    assert delivery["checkedAt"]


def test_an_unchanged_pass_records_in_sync(world):
    world.pass_(("ITL.Website",))
    world.pass_(("ITL.Website",))
    assert [r["state"] for r in world.status["delivery"]["repos"]] == ["in sync"]


def test_a_repo_that_left_the_scope_leaves_the_delivery_list(world):
    world.pass_(("ITL.Website", "ITL.Accelerator"))
    world.pass_(("ITL.Website",))
    assert [r["repo"] for r in world.status["delivery"]["repos"]] == ["ITlusions/ITL.Website"]


def test_the_preflight_before_a_rotation_does_not_write_the_delivery(world):
    rotate_setup(world)
    patches_before = len(world.status_patches)
    world.fail_all_sets = "HTTP 403: Resource not accessible by integration"
    with pytest.raises(RuntimeError):
        world.pass_(("ITL.Website", "ITL.Accelerator"))      # the preflight fails, nothing is recorded
    assert len(world.status_patches) == patches_before


# --- when the automatic path does not apply -----------------------------------------------------

def test_without_configure_github_the_old_configmap_flow_is_unchanged(world):
    world.pass_(("ITL.Website",), configure_github=False)
    assert world.status == {} and world.status_patches == []
    with pytest.raises(RuntimeError, match="repo scope changed"):
        world.pass_(("ITL.Website", "Other"), configure_github=False)


def test_an_org_wide_integration_keeps_the_old_flow(world):
    world.pass_((), repo_names=None)
    assert world.status == {}


def test_switching_it_off_keeps_the_old_flow(world, rec):
    rec.AUTO_ROTATE_AUDIENCE = False
    world.pass_(("ITL.Website",))
    assert "audiences" not in world.status                     # the old, ConfigMap based flow
    with pytest.raises(RuntimeError, match="repo scope changed"):
        world.pass_(("ITL.Website", "Other"))


def test_without_a_cr_name_the_old_flow_is_used(world):
    world.pass_(("ITL.Website",), cr_name=None)
    assert world.status == {}


def test_the_old_error_message_points_at_the_automatic_path(world):
    world.pass_(("ITL.Website",), configure_github=False)
    with pytest.raises(RuntimeError, match="rotates by itself"):
        world.pass_(("ITL.Website", "Other"), configure_github=False)


# --- retiring old audiences ---------------------------------------------------------------------

def previous_entry(value, hours):
    return {"value": value, "retireAfter": (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()}


def test_an_expired_previous_audience_is_dropped_from_the_status(world):
    rotate_setup(world)
    world.status["audiences"]["previous"] = {"write": previous_entry("u:1:old", -1), "read": previous_entry("u:1:older", 5)}
    world.pass_(("ITL.Website",))
    assert "write" not in world.status["audiences"]["previous"]
    assert world.status["audiences"]["previous"]["read"]["value"] == "u:1:older"


def test_a_malformed_retire_time_is_dropped_too(world):
    rotate_setup(world)
    world.status["audiences"]["previous"] = {"write": {"value": "u:1:x", "retireAfter": "soon"}}
    world.pass_(("ITL.Website",))
    assert "write" not in world.status["audiences"]["previous"]


# --- wiring in reconcile() ----------------------------------------------------------------------

def test_reconcile_hands_the_cr_name_and_status_to_the_strategy(world, rec, monkeypatch):
    seen = {}

    class Recorder:
        def provision(self, spec):
            seen["spec"] = spec
            return ["ok"], "u:1:w", "u:1:r"

    monkeypatch.setitem(rec.STRATEGIES, "github-oidc", Recorder())
    cr = {"metadata": {"name": CR}, "status": {"audiences": {"write": {"value": "u:1:w"}}},
          "spec": {"clientId": CR, "forgejoUsername": "bot", "org": "ITlusions", "repoProvider": "github",
                   "repoOrg": "ITlusions", "repoNames": ["A", "B"], "authStrategy": "github-oidc"}}
    monkeypatch.setattr(rec, "patch_status", lambda *a, **k: None)
    rec.reconcile(cr)
    assert seen["spec"].cr_name == CR
    assert seen["spec"].status_audiences == {"write": {"value": "u:1:w"}}
