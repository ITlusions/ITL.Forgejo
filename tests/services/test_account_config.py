"""The configuration editor's rules: what a submitted form may change, what is refused and what a change does."""

import pytest

from base.services import account_config as ac

SPEC = {"clientId": "web-ci", "forgejoUsername": "web-ci-bot", "org": "ITlusions", "repoOrg": "ITlusions",
        "repoProvider": "github", "authStrategy": "github-oidc", "accessLevel": "write", "scope": "write:package",
        "repoName": "ITL.Website", "configureGithub": True}
ORGS = frozenset({"ITlusions"})


def form(**fields):
    base = {"authStrategy": "github-oidc", "accessLevel": "write", "scope": "write:package", "configureGithub": "on"}
    return {**base, **{k: v for k, v in fields.items() if v is not None}}


def build(params, spec=SPEC):
    return ac.build_updates(params, spec, ORGS)


# -- parsing and validation ---------------------------------------------------------------------------------------

def test_a_plain_form_changes_nothing():
    updates, problems = build(form())
    assert problems == [] and ac.changed_keys(SPEC, updates) == []


def test_a_form_without_repositories_leaves_them_alone():
    updates, _ = build(form())
    assert "repoName" not in updates and "repoNames" not in updates         # an old or partial form cannot wipe them


def test_a_missing_auth_strategy_keeps_the_current_one_instead_of_blanking_it():
    updates, problems = build({"accessLevel": "write"})
    assert problems == [] and updates["authStrategy"] == "github-oidc"


def test_one_repository_is_repoName_several_are_repoNames():
    one, _ = build(form(repos="ITL.CLI"))
    assert (one["repoName"], one["repoNames"]) == ("ITL.CLI", None)
    many, _ = build(form(repos="b\na, c  b"))
    assert (many["repoName"], many["repoNames"]) == (None, ["a", "b", "c"])


def test_the_repository_order_is_canonical():
    assert ac.parse_repos("zeta\nalpha, mid") == ["alpha", "mid", "zeta"]


def test_an_empty_list_is_refused_without_the_org_wide_confirmation():
    _, problems = build(form(repos=""))
    assert any("org-wide" in p for p in problems)
    updates, problems = build(form(repos="", confirmOrgWide="on"))
    assert problems == [] and updates["repoName"] is None and updates["repoNames"] is None


def test_several_repositories_need_an_oidc_strategy():
    _, problems = build(form(authStrategy="client-secret", repos="a\nb"))
    assert any("covers one repository" in p for p in problems)


def test_a_repository_name_is_checked():
    _, problems = build(form(repos="good\nbad name!"))
    assert any("name!" in p for p in problems)          # the space splits it into two names; the second is invalid


@pytest.mark.parametrize("strategy,provider", [("github-oidc", "forgejo"), ("forgejo-oidc", "github")])
def test_the_provider_must_fit_the_strategy(strategy, provider):
    _, problems = build(form(authStrategy=strategy, repoProvider=provider))
    assert any("needs repoProvider" in p for p in problems)


def test_the_organization_must_be_allowed():
    _, problems = build(form(repoOrg="Evil"))
    assert any("allowedOrgs" in p for p in problems)
    updates, problems = build(form(repoOrg="ITlusions"))
    assert problems == [] and updates["repoOrg"] == "ITlusions"


def test_a_scope_is_checked_and_empty_means_the_default():
    _, problems = build(form(scope="write package"))
    assert any("scope" in p for p in problems)
    updates, _ = build(form(scope=""))
    assert updates["scope"] is None                                           # removes the key, the CRD default applies


def test_the_access_level_must_be_read_or_write():
    _, problems = build(form(accessLevel="admin"))
    assert any("accessLevel" in p for p in problems)


def test_signed_jwt_takes_a_secret_and_a_key():
    spec = {**SPEC, "authStrategy": "signed-jwt"}
    updates, problems = ac.build_updates(form(authStrategy="signed-jwt", certSecretName="web-cert"), spec, ORGS)
    assert problems == [] and updates["signedJwt"] == {"certSecretName": "web-cert", "certSecretKey": "tls.crt"}
    _, problems = ac.build_updates(form(authStrategy="signed-jwt", certSecretName="Not A Name"), spec, ORGS)
    assert any("certSecretName" in p for p in problems)


def test_external_oidc_only_takes_its_own_fields():
    spec = {**SPEC, "authStrategy": "external-oidc", "repoProvider": "gitlab"}
    updates, problems = ac.build_updates(form(authStrategy="external-oidc", repos="x", repoOrg="Evil"), spec, ORGS)
    assert problems == []
    assert "repoName" not in updates and "repoOrg" not in updates and "configureGithub" not in updates


def test_an_unknown_strategy_is_refused():
    _, problems = build(form(authStrategy="password"))
    assert any("authStrategy" in p for p in problems)


# -- what a change does -------------------------------------------------------------------------------------------

def test_no_change_has_no_effect():
    updates, _ = build(form())
    assert ac.effects(SPEC, updates) == []


def test_a_new_repository_mints_an_audience_and_says_how_it_arrives():
    updates, _ = build(form(repos="ITL.Website\nITL.Other"))
    text = " ".join(ac.effects(SPEC, updates))
    assert "new audience" in text and "writes the new one to the GitHub variables" in text and "ITL.Other" in text


def test_without_configure_github_the_effect_says_to_copy_by_hand():
    spec = {**SPEC, "configureGithub": False}
    updates, _ = ac.build_updates({"authStrategy": "github-oidc", "accessLevel": "write", "scope": "read:package"}, spec, ORGS)
    assert "copy the new audience" in " ".join(ac.effects(spec, updates))


def test_removing_a_repository_warns_that_the_old_audience_cannot_be_deleted():
    spec = {**SPEC, "repoName": None, "repoNames": ["a", "b"]}
    updates, _ = ac.build_updates(form(repos="a"), spec, ORGS)
    text = " ".join(ac.effects(spec, updates))
    assert "Removed repositories: b" in text and "cannot be deleted" in text


def test_going_org_wide_is_called_out():
    updates, _ = build(form(repos="", confirmOrgWide="on"))
    assert "Org-wide" in " ".join(ac.effects(SPEC, updates))


def test_an_access_level_change_does_not_claim_a_new_audience():
    updates, _ = build(form(accessLevel="read"))
    text = " ".join(ac.effects(SPEC, updates))
    assert "team permission" in text and "new audience" not in text


def test_switching_configure_github_off_says_what_stays_behind():
    params = {"authStrategy": "github-oidc", "accessLevel": "write", "scope": "write:package"}
    updates, _ = build(params)
    assert "already written stay" in " ".join(ac.effects(SPEC, updates))


def test_the_same_repositories_in_another_order_are_not_a_change():
    spec = {**SPEC, "repoName": None, "repoNames": ["b", "a"]}
    updates, _ = ac.build_updates(form(repos="a\nb"), spec, ORGS)
    assert ac.changed_keys(spec, updates) == []


def test_merged_removes_keys_set_to_none():
    assert "scope" not in ac.merged(SPEC, {"scope": None}) and ac.merged(SPEC, {"scope": "x"})["scope"] == "x"
