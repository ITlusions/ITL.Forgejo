"""exec_shim.py's create-authorized-integration validation, with focus on external-oidc issuers.

The shim is a security allow-list in front of `forgejo admin ...`; these tests pin both what the
external-oidc extension accepts and that github/forgejo/keycloak behaviour did not move.
"""

import builtins
import importlib.util
import io
import json
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "charts" / "itl-forgejo" / "scripts" / "security" / "exec_shim.py"
ENV = {
    "FORGEJO_NAMESPACE": "forgejo", "FORGEJO_RELEASE_NAME": "forgejo",
    "KEYCLOAK_URL": "https://sts.example.test", "KEYCLOAK_REALM": "realm",
}
GITLAB = "https://gitlab.example.test"
GITHUB = "https://token.actions.githubusercontent.com"
FORGEJO = "urn:forgejo:authorized-integrations:actions"
KEYCLOAK = "https://sts.example.test/realms/realm"
PROJECT = ("--claim-eq", "project_path=acme/payments-lib")
PROTECTED = ("--claim-eq", "ref_protected=true")


@pytest.fixture
def shim(monkeypatch):
    for key, value in ENV.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("EXTERNAL_OIDC_ALLOWED_ISSUERS", raising=False)
    real_open = builtins.open
    monkeypatch.setattr(builtins, "open", lambda path, *a, **k: io.StringIO("tok")
                        if str(path).startswith("/var/run/secrets/") else real_open(path, *a, **k))
    spec = importlib.util.spec_from_file_location("exec_shim_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(builtins, "open", real_open)
    module.calls = []
    monkeypatch.setattr(module, "forgejo_exec", lambda *args: module.calls.append(args) or '{"audience": "u:1:x"}')
    return module


@pytest.fixture
def listed(shim):
    shim.EXTERNAL_OIDC_ALLOWED_ISSUERS = GITLAB
    return shim


def body(issuer=GITLAB, rules=(PROJECT, PROTECTED), **extra):
    result = {"username": "bot", "name": "n", "issuer": issuer, "scope": "write:package",
              "claim_rules": [{"flag": f, "claim": c} for f, c in rules]}
    result.update(extra)
    return result


def create(shim, **kwargs):
    return shim.handle_create_authorized_integration(body(**kwargs))


def refused(shim, match, **kwargs):
    with pytest.raises(ValueError, match=match):
        create(shim, **kwargs)
    assert shim.calls == []


# --- accepted shapes -------------------------------------------------------------------------

def test_project_and_protected_ref_accepted(listed):
    assert create(listed) == {"audience": "u:1:x"}
    args = listed.calls[0]
    assert args[args.index("--issuer") + 1] == GITLAB
    assert args.count("--claim-eq") == 2 and "--claim-glob" not in args


@pytest.mark.parametrize("ref_rule", [
    ("--claim-glob", "ref=release/*"),
    ("--claim-glob-in", "ref=main,v*,release/*"),
])
def test_ref_rules_accepted(listed, ref_rule):
    create(listed, rules=(PROJECT, PROTECTED, ref_rule))
    assert ref_rule[0] in listed.calls[0]


def test_project_only_and_nested_groups_accepted(listed):
    create(listed, rules=(("--claim-eq", "project_path=acme/team/sub/payments-lib"),))
    assert len(listed.calls) == 1


def test_trailing_slash_on_either_side_is_normalized(shim):
    shim.EXTERNAL_OIDC_ALLOWED_ISSUERS = GITLAB + "/"
    create(shim, issuer=GITLAB)
    create(shim, issuer=GITLAB + "/")
    for args in shim.calls:
        assert args[args.index("--issuer") + 1] == GITLAB


# --- refusals --------------------------------------------------------------------------------

@pytest.mark.parametrize("allowed", ["", "https://other.example.test", GITLAB + ".evil.test", " , "])
def test_unlisted_issuer_or_empty_allow_list(shim, allowed):
    shim.EXTERNAL_OIDC_ALLOWED_ISSUERS = allowed
    refused(shim, "fixed allowlist")


def test_double_trailing_slash_is_not_the_listed_issuer(listed):
    refused(listed, "fixed allowlist", issuer=GITLAB + "//")


def test_missing_project_claim(listed):
    refused(listed, "requires a --claim-eq project_path", rules=(PROTECTED,))
    refused(listed, "requires a --claim-eq project_path", rules=(PROTECTED, ("--claim-glob", "ref=main")))


def test_project_claim_with_wrong_flag_is_not_a_project_claim(listed):
    refused(listed, "does not match", rules=(("--claim-glob", "project_path=acme/*"), PROTECTED))


def test_issuer_wide_project_values_refused(listed):
    for value in ("*", "acme", "acme/*", "/acme/x", "acme//x", "acme/x/"):
        refused(listed, "does not match", rules=(("--claim-eq", f"project_path={value}"),))


@pytest.mark.parametrize("rule", [
    ("--claim-eq", "sub=repo:acme/x:*"),
    ("--claim-eq", "repository=acme/x"),
    ("--claim-eq", "azp=bot"),
    ("--claim-eq", "ref=main"),
    ("--claim-glob", "sub=*"),
    ("--claim-glob", "project_path=acme/*"),
    ("--claim-glob-in", "sub=a,b"),
    ("--claim-eq", "ref_protected=false"),
    ("--claim-eq", "ref_protected=true,x"),
    ("--claim-glob", "ref_protected=*"),
])
def test_wrong_claim_name_or_value(listed, rule):
    refused(listed, "does not match", rules=(PROJECT, rule))


@pytest.mark.parametrize("flag", ["--claim-in", "--repo", "--scope", "--issuer", "--claim-regex", "", None])
def test_unknown_flag(listed, flag):
    refused(listed, "invalid claim_rules entry", rules=(PROJECT, (flag, "ref=main")))


@pytest.mark.parametrize("value", [
    "x" * 129,
    "a b", "a;rm -rf /", "a$(id)", "a`id`", "a\nb", "a|b", "a&b", "a'b", 'a"b', "../x*" + "é",
    "main,,v*", ",main", "main,",
])
def test_ref_values_with_bad_characters_or_length(listed, value):
    flag = "--claim-glob-in" if "," in value else "--claim-glob"
    refused(listed, "does not match", rules=(PROJECT, (flag, f"ref={value}")))


def test_glob_in_over_ten_patterns(listed):
    refused(listed, "does not match", rules=(PROJECT, ("--claim-glob-in", "ref=" + ",".join(["a"] * 11))))


def test_glob_in_with_one_pattern_must_use_plain_glob(listed):
    refused(listed, "does not match", rules=(PROJECT, ("--claim-glob-in", "ref=main")))


def test_over_long_project_values(listed):
    refused(listed, "does not match", rules=(("--claim-eq", "project_path=" + "a" * 129 + "/x"),))
    refused(listed, "does not match", rules=(("--claim-eq", "project_path=" + "/".join(["a"] * 11)),))


def test_too_many_rules_and_duplicates(listed):
    refused(listed, "too many", rules=(PROJECT, PROTECTED, ("--claim-glob", "ref=a"), ("--claim-glob-in", "ref=a,b")))
    refused(listed, "duplicate", rules=(PROJECT, PROJECT))
    refused(listed, "duplicate", rules=(PROJECT, ("--claim-glob", "ref=a"), ("--claim-glob-in", "ref=a,b")))


def test_legacy_single_claim_is_refused_for_external_issuers(listed):
    request = body()
    del request["claim_rules"]
    request["claim_eq"] = "ref_protected=true"
    with pytest.raises(ValueError, match="claim_rules, not claim_eq"):
        listed.handle_create_authorized_integration(request)
    assert listed.calls == []


def test_injection_in_other_fields_cannot_add_rules(listed):
    # username/name/scope are passed as separate argv entries, never through a shell.
    create(listed, username="bot; id", name="n --claim-eq x=y")
    args = listed.calls[0]
    assert args.count("--claim-eq") == 2 and "bot; id" in args


# --- existing issuers unchanged --------------------------------------------------------------

def test_external_flags_and_claims_do_not_widen_the_existing_issuers(listed):
    listed.EXTERNAL_OIDC_ALLOWED_ISSUERS = GITLAB + "," + GITHUB + "," + FORGEJO
    repo = {"flag": "--claim-eq", "claim": "repository=acme/x"}
    for issuer, rule in [
        (GITHUB, {"flag": "--claim-glob-in", "claim": "repository=acme/x,acme/y"}),
        (GITHUB, {"flag": "--claim-eq", "claim": "project_path=acme/x"}),
        (GITHUB, {"flag": "--claim-eq", "claim": "repository_owner=acme"}),
        (FORGEJO, {"flag": "--claim-glob-in", "claim": "sub=repo:acme/x:*,repo:acme/y:*"}),
        (FORGEJO, {"flag": "--claim-glob", "claim": "ref=main"}),
        (KEYCLOAK, {"flag": "--claim-eq", "claim": "ref_protected=true"}),
    ]:
        request = body(issuer=issuer)
        request["claim_rules"] = [rule]
        with pytest.raises(ValueError):
            listed.handle_create_authorized_integration(request)
    # An allow-listed github/forgejo issuer string never gets the external shapes or flags.
    request = body(issuer=GITHUB)
    request["claim_rules"] = [repo, {"flag": "--claim-eq", "claim": "ref_protected=true"}]
    with pytest.raises(ValueError):
        listed.handle_create_authorized_integration(request)
    assert listed.calls == []


@pytest.mark.parametrize("issuer, flag, claim", [
    (GITHUB, "--claim-eq", "repository=acme/x"),
    (FORGEJO, "--claim-glob", "sub=repo:acme/x:*"),
    (KEYCLOAK, "--claim-eq", "azp=my-client"),
])
def test_existing_issuers_accept_exactly_what_they_did(shim, issuer, flag, claim):
    request = body(issuer=issuer)
    request["claim_rules"] = [{"flag": flag, "claim": claim}]
    shim.handle_create_authorized_integration(request)
    assert shim.calls[0][-2:] == (flag, claim) or flag in shim.calls[0]
    assert shim.calls[0][shim.calls[0].index("--issuer") + 1] == issuer


def test_existing_issuers_keep_their_refusals_with_an_empty_allow_list(shim):
    for issuer, rule in [
        (GITHUB, ("--claim-glob-in", "repository=a/b,c/d")),
        (GITHUB, ("--claim-eq", "repository=*")),
        (FORGEJO, ("--claim-glob", "sub=*")),
        (KEYCLOAK, ("--claim-eq", "azp=a b")),
    ]:
        request = body(issuer=issuer)
        request["claim_rules"] = [{"flag": rule[0], "claim": rule[1]}]
        with pytest.raises(ValueError):
            shim.handle_create_authorized_integration(request)
    assert shim.calls == []


def test_legacy_claim_eq_still_works_for_keycloak(shim):
    shim.handle_create_authorized_integration(
        {"username": "bot", "name": "n", "issuer": KEYCLOAK, "scope": "write:package", "claim_eq": "azp=my-client"})
    assert "azp=my-client" in shim.calls[0]


def test_unknown_issuer_message_is_unchanged(shim):
    with pytest.raises(ValueError, match="issuer not in the fixed allowlist: 'https://x.example'"):
        create(shim, issuer="https://x.example")


# --- GitHub repo lists (--claim-in), what the reconciler sends for spec.repoNames ----------------

def _github_in(shim, value, flag="--claim-in"):
    request = body(issuer=GITHUB)
    request["claim_rules"] = [{"flag": flag, "claim": f"repository={value}"}]
    return shim.handle_create_authorized_integration(request)


@pytest.mark.parametrize("value", [
    "acme/a",
    "acme/a,acme/b",
    "ITlusions/ITL.Website,ITlusions/ITL.ControlPlane.ResourceProvider.Accelerator",
    ",".join(f"acme/r{i}" for i in range(50)),
])
def test_github_repo_list_accepted(shim, value):
    assert _github_in(shim, value) == {"audience": "u:1:x"}
    assert shim.calls[0][-2:] == ("--claim-in", f"repository={value}")


@pytest.mark.parametrize("value", [
    ",".join(f"acme/r{i}" for i in range(51)),   # over the cap
    "acme/a,,acme/b",                             # empty item
    "acme/a,",                                    # trailing comma
    ",acme/a",
    "acme/a, acme/b",                             # whitespace
    "acme/*",                                     # wildcard
    "acme/a,acme/*",
    "acme",                                       # not org/repo
    "acme/a;rm -rf /",                            # shell metacharacters
    "acme/a acme/b",
    "",
])
def test_github_repo_list_refused(shim, value):
    with pytest.raises(ValueError):
        _github_in(shim, value)
    assert shim.calls == []


def test_claim_in_is_only_for_github_repo_lists(listed):
    listed.EXTERNAL_OIDC_ALLOWED_ISSUERS = GITLAB + "," + GITHUB + "," + FORGEJO
    for issuer, claim in [
        (KEYCLOAK, "azp=a,b"),
        (FORGEJO, "sub=repo:acme/a:*,repo:acme/b:*"),
        (GITLAB, "project_path=acme/a,acme/b"),
        (GITHUB, "repository_owner=acme"),   # right flag, wrong claim name
        (GITHUB, "azp=acme/a,acme/b"),
    ]:
        request = body(issuer=issuer)
        request["claim_rules"] = [{"flag": "--claim-in", "claim": claim}]
        with pytest.raises(ValueError):
            listed.handle_create_authorized_integration(request)
    assert listed.calls == []


def test_nothing_is_secret_in_the_forgejo_command(listed):
    create(listed)
    assert "secret" not in json.dumps(listed.calls).lower()
