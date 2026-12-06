"""POST handlers: flashes, audit entries and the CR patches must match the stored reference."""

import urllib.parse

from manage.support import assert_matches_reference, make_cr


def form(*pairs):
    return urllib.parse.urlencode(pairs).encode()


def base_world(world):
    world.crs = [
        make_cr("itl-website-ci", repo_name="ITL.Website"),
        make_cr("itl-portal-ci", repo_names=["ITL.Portal"]),
        make_cr("secret-ci", repo_name="Secret", strategy="client-secret"),
        make_cr("pending-ci", repo_name="Pending", annotations={"ci.itl.io/delete-requested": "true"}),
    ]
    world.repos = {"ITlusions": ["ITL.Website", "ITL.Portal"]}


# reprovision ----------------------------------------------------------------------------------

def test_reprovision_nothing_selected(world, client):
    base_world(world)
    assert_matches_reference(world, client, "POST", "/manage/reprovision", b"")


def test_reprovision_mixed_selection(world, client):
    base_world(world)
    world.orgs = {"ITlusions"}
    world.provision = {
        "ITlusions/Fresh": (True, "created fresh-ci"),
        "ITlusions/Known": (False, "already onboarded"),
        "ITlusions/Boom": RuntimeError("it's down"),
    }
    body = form(("org_repo", "ITlusions/Fresh"), ("org_repo", "ITlusions/Known"), ("org_repo", "ITlusions/Boom"),
                ("org_repo", "no-slash"), ("org_repo", "Evil/Repo"), ("org_repo", " ITlusions/Spaced "))
    _, log = assert_matches_reference(world, client, "POST", "/manage/reprovision", body)
    assert ("audit", "manager@example.test", "Re-provisioned", "ITlusions/Fresh") in log
    assert not any(entry[3] == "ITlusions/Known" for entry in log if entry[0] == "audit")


# edit -----------------------------------------------------------------------------------------

def test_edit_requires_ns_and_name(world, client):
    base_world(world)
    assert_matches_reference(world, client, "POST", "/manage/accounts/edit", form(("ns", "forgejo")))


def test_edit_saves_and_audits_changes(world, client):
    base_world(world)
    body = form(("ns", "forgejo"), ("name", "itl-website-ci"), ("authStrategy", "signed-jwt"), ("accessLevel", "read"),
                ("teamName", "ci-publishers"), ("scope", "read:package"), ("configureForgejo", "on"))
    _, log = assert_matches_reference(world, client, "POST", "/manage/accounts/edit", body)
    assert log[0][0] == "patch" and log[1][:3] == ("audit", "manager@example.test", "Patched spec")


def test_edit_no_changes_and_defaults(world, client):
    base_world(world)
    body = form(("ns", "forgejo"), ("name", "itl-website-ci"), ("authStrategy", "github-oidc"), ("scope", "write:package"),
                ("teamName", "ci-publishers"), ("configureGithub", "1"))
    assert_matches_reference(world, client, "POST", "/manage/accounts/edit", body)


def test_edit_failure_and_unknown_cr(world, client):
    base_world(world)
    world.patch_error = "forbidden 'x'"
    assert_matches_reference(world, client, "POST", "/manage/accounts/edit", form(("ns", "forgejo"), ("name", "itl-website-ci")))
    assert_matches_reference(world, client, "POST", "/manage/accounts/edit", form(("ns", "forgejo"), ("name", "ghost-ci")))


# add-repo -------------------------------------------------------------------------------------

def test_add_repo_validation(world, client):
    base_world(world)
    assert_matches_reference(world, client, "POST", "/manage/accounts/add-repo", form(("ns", "forgejo"), ("name", "itl-website-ci")))
    assert_matches_reference(world, client, "POST", "/manage/accounts/add-repo",
                  form(("ns", "forgejo"), ("name", "ghost-ci"), ("repo", "X")))
    assert_matches_reference(world, client, "POST", "/manage/accounts/add-repo",
                  form(("ns", "forgejo"), ("name", "secret-ci"), ("repo", "X")))


def test_add_repo_folds_existing_repo(world, client):
    base_world(world)
    _, log = assert_matches_reference(world, client, "POST", "/manage/accounts/add-repo",
                           form(("ns", "forgejo"), ("name", "itl-website-ci"), ("repo", "New.Repo")))
    assert log[0] == ("patch", "forgejo", "itl-website-ci",
                      {"repoNames": ["ITL.Website", "New.Repo"], "repoName": None})
    assert_matches_reference(world, client, "POST", "/manage/accounts/add-repo",
                  form(("ns", "forgejo"), ("name", "itl-portal-ci"), ("repo", "Another")))


def test_add_repo_failure(world, client):
    base_world(world)
    world.patch_error = "boom"
    assert_matches_reference(world, client, "POST", "/manage/accounts/add-repo",
                  form(("ns", "forgejo"), ("name", "itl-website-ci"), ("repo", "New")))


# grant-access ---------------------------------------------------------------------------------

def test_grant_access_validation(world, client):
    base_world(world)
    assert_matches_reference(world, client, "POST", "/manage/accounts/grant-access", form(("target", "nobar"), ("repo", "R")))
    assert_matches_reference(world, client, "POST", "/manage/accounts/grant-access", form(("target", "forgejo|x"), ("repo", "")))
    assert_matches_reference(world, client, "POST", "/manage/accounts/grant-access",
                  form(("ns", "forgejo"), ("name", "itl-website-ci"), ("target", "forgejo|ghost-ci"), ("repo", "R")))
    assert_matches_reference(world, client, "POST", "/manage/accounts/grant-access",
                  form(("ns", "forgejo"), ("name", "itl-website-ci"), ("target", "forgejo|secret-ci"), ("repo", "R")))


def test_grant_access_success_back_to_origin_page(world, client):
    base_world(world)
    body = form(("ns", "forgejo"), ("name", "itl-website-ci"), ("target", "forgejo|itl-portal-ci"),
                ("repo", "ITL.Website"), ("accessLevel", "read"))
    _, log = assert_matches_reference(world, client, "POST", "/manage/accounts/grant-access", body)
    assert log[1] == ("audit", "manager@example.test", "Granted access", "itl-portal-ci → ITL.Website (read)")


def test_grant_access_without_origin_shows_integrations(world, client):
    base_world(world)
    assert_matches_reference(world, client, "POST", "/manage/accounts/grant-access",
                  form(("target", "forgejo|itl-portal-ci"), ("repo", "ITL.Website")))
    world.patch_error = "nope"
    assert_matches_reference(world, client, "POST", "/manage/accounts/grant-access",
                  form(("target", "forgejo|itl-portal-ci"), ("repo", "ITL.Website")))


# delete ---------------------------------------------------------------------------------------

def test_delete_confirmation_mismatch(world, client):
    base_world(world)
    assert_matches_reference(world, client, "POST", "/manage/accounts/delete",
                  form(("ns", "forgejo"), ("name", "itl-website-ci"), ("confirm", "wrong")))
    assert_matches_reference(world, client, "POST", "/manage/accounts/delete", form(("ns", "forgejo"), ("name", ""), ("confirm", "")))


def test_delete_success_and_failure(world, client):
    base_world(world)
    body = form(("ns", "forgejo"), ("name", "itl-website-ci"), ("confirm", "itl-website-ci"))
    _, log = assert_matches_reference(world, client, "POST", "/manage/accounts/delete", body)
    assert log == [("delete", "forgejo", "itl-website-ci", "manager@example.test"),
                   ("audit", "manager@example.test", "Requested deletion", "itl-website-ci")]
    world.delete_error = "it's locked"
    assert_matches_reference(world, client, "POST", "/manage/accounts/delete", body)


def test_post_requires_manager(world, client):
    base_world(world)
    world.managers = ["someone-else@example.test"]
    for path in ("/manage/reprovision", "/manage/accounts/edit", "/manage/accounts/add-repo",
                 "/manage/accounts/delete", "/manage/accounts/grant-access"):
        assert_matches_reference(world, client, "POST", path, form(("ns", "forgejo"), ("name", "itl-website-ci")))
    assert_matches_reference(world, client, "POST", "/manage/reprovision", b"", identity="")
