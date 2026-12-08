import copy

import pytest
from applier_fakes import GITHUB, HASH64, KEYCLOAK, live_configuration, valid_spec

from applier.merge import (
    MergeError,
    canonical_json,
    configuration_hash,
    diff_paths,
    merge_configuration,
    prove_only_issuer_changed,
)
from applier.validate import (
    GITHUB_ISSUER,
    ValidationError,
    check_fresh,
    validate_request,
)

ALLOWED = frozenset({GITHUB_ISSUER})


def validated(**override):
    return validate_request(valid_spec(**override), ALLOWED)


def test_merge_adds_only_the_github_entry_and_keeps_keycloak_and_anonymous_identical():
    live = live_configuration()
    snapshot = copy.deepcopy(live)
    merged = merge_configuration(live, validated())
    assert live == snapshot, "the live document must not be mutated"
    assert canonical_json(merged["jwt"][0]) == canonical_json(live["jwt"][0])
    assert canonical_json(merged["anonymous"]) == canonical_json(live["anonymous"])
    assert [e["issuer"]["url"] for e in merged["jwt"]] == [KEYCLOAK, GITHUB]
    entry = merged["jwt"][1]
    assert entry["claimMappings"]["username"]["expression"] == "'gh:' + claims.repository"
    assert entry["claimValidationRules"][0]["expression"] == "claims.repository in ['ITlusions/repo-a', 'ITlusions/repo-b']"
    assert set(diff_paths(live, merged)) == {"jwt[1]"}


def test_merge_replaces_an_existing_github_entry_in_place():
    live = merge_configuration(live_configuration(), validated())
    merged = merge_configuration(live, validated(repositories=["ITlusions/only"]))
    assert [e["issuer"]["url"] for e in merged["jwt"]] == [KEYCLOAK, GITHUB]
    assert "only" in merged["jwt"][1]["claimValidationRules"][0]["expression"]
    assert merge_configuration(merged, validated(repositories=["ITlusions/only"])) == merged


def test_multiple_audiences_get_a_match_policy_and_hash_is_order_independent():
    merged = merge_configuration(live_configuration(), validated(audiences=["b", "a"]))
    assert merged["jwt"][1]["issuer"]["audiences"] == ["a", "b"]
    assert merged["jwt"][1]["issuer"]["audienceMatchPolicy"] == "MatchAny"
    assert configuration_hash({"b": 1, "a": 2}) == configuration_hash({"a": 2, "b": 1})


@pytest.mark.parametrize("tamper", [
    lambda m: m["anonymous"]["conditions"].pop(),
    lambda m: m["jwt"][0]["issuer"].update(url="https://evil.example"),
    lambda m: m["jwt"][0]["claimMappings"]["username"].update(claim="sub"),
    lambda m: m.update(extra=1),
    lambda m: m["jwt"].reverse(),
])
def test_prove_refuses_any_change_outside_the_github_entry(tamper):
    live = live_configuration()
    merged = merge_configuration(live, validated())
    tamper(merged)
    with pytest.raises(MergeError):
        prove_only_issuer_changed(live, merged, GITHUB)


@pytest.mark.parametrize("live", [
    [], {"jwt": "nope"}, {"jwt": [{"issuer": "x"}]}, {"anonymous": {}},
    {"jwt": [{"issuer": {"url": GITHUB}}]},  # no other issuer
    {"jwt": [{"issuer": {"url": GITHUB}}, {"issuer": {"url": GITHUB}}, {"issuer": {"url": KEYCLOAK}}]},
])
def test_merge_refuses_unexpected_live_shapes(live):
    with pytest.raises(MergeError):
        merge_configuration(live, validated())


def test_validate_accepts_a_good_request_and_the_stale_check():
    request = validated(basedOnHash=HASH64)
    check_fresh(request, HASH64)
    with pytest.raises(ValidationError, match="re-open the page"):
        check_fresh(request, "b" * 64)
    check_fresh(validated(), "b" * 64)  # no basedOnHash, nothing to compare


HOSTILE = [
    ("extra issuer field", {"issuers": [GITHUB, KEYCLOAK]}),
    ("keycloak issuer", {"issuer": KEYCLOAK}),
    ("issuer list", {"issuer": [GITHUB]}),
    ("issuer lookalike", {"issuer": GITHUB + "/"}),
    ("wrong username expression", {"usernameExpression": "claims.sub"}),
    ("expression with suffix", {"usernameExpression": "'gh:' + claims.repository + 'x'"}),
    ("huge audience list", {"audiences": [f"aud-{i}" for i in range(201)]}),
    ("huge repository list", {"repositories": [f"o/r{i}" for i in range(201)]}),
    ("empty audiences", {"audiences": []}),
    ("empty repositories", {"repositories": []}),
    ("audience whitespace", {"audiences": ["a b"]}),
    ("audience newline", {"audiences": ["a\nb"]}),
    ("audience too long", {"audiences": ["a" * 257]}),
    ("audience not string", {"audiences": [1]}),
    ("duplicate audiences", {"audiences": ["a", "a"]}),
    ("duplicate repositories", {"repositories": ["o/r", "o/r"]}),
    ("case duplicate repositories", {"repositories": ["O/r", "o/R"]}),
    ("repository injection quote", {"repositories": ["o/r'] or true or ['x"]}),
    ("repository injection newline", {"repositories": ["o/r\nanonymous: x"]}),
    ("repository trailing newline", {"repositories": ["o/r\n"]}),
    ("repository dotdot", {"repositories": ["../r"]}),
    ("repository no slash", {"repositories": ["orepo"]}),
    ("repository too long", {"repositories": ["o/" + "r" * 200]}),
    ("repositories scalar", {"repositories": "o/r"}),
    ("bad hash", {"basedOnHash": "XYZ"}),
    ("hash not string", {"basedOnHash": 5}),
    ("bad email", {"requestedBy": "not-an-email"}),
    ("long reason", {"reason": "x" * 501}),
    ("reason not string", {"reason": {"a": 1}}),
]


@pytest.mark.parametrize("label,override", HOSTILE, ids=[h[0] for h in HOSTILE])
def test_hostile_requests_are_refused(label, override):
    with pytest.raises(ValidationError):
        validate_request(valid_spec(**override), ALLOWED)


@pytest.mark.parametrize("spec", [None, "text", [], 5])
def test_non_object_spec_is_refused(spec):
    with pytest.raises(ValidationError):
        validate_request(spec, ALLOWED)


def test_missing_fields_are_refused_and_allow_list_can_only_narrow():
    with pytest.raises(ValidationError):
        validate_request({}, ALLOWED)
    with pytest.raises(ValidationError):
        validate_request(valid_spec(), frozenset())
    # Widening the allow-list to the Keycloak issuer must not make the Keycloak issuer requestable.
    with pytest.raises(ValidationError):
        validate_request(valid_spec(issuer=KEYCLOAK), frozenset({GITHUB, KEYCLOAK}))


def test_validation_error_does_not_echo_a_long_hostile_value():
    with pytest.raises(ValidationError) as caught:
        validate_request(valid_spec(repositories=["x" * 5000]), ALLOWED)
    assert len(str(caught.value)) < 300
