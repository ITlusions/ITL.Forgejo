"""Remove-access, the repoNames helpers and the org repo lookup (cache, retry, unreadable)."""

import urllib.error

from base.services import ciintegrations, github, org_repos
from integrations2.support import IDENTITY, audits, make_cr, patches, post, text_of

# remove access --------------------------------------------------------------------------------


def two_repo_world(world):
    world.crs = [make_cr("a-ci", repo_names=["R1", "R2"]), make_cr("b-ci", repo_name="R1"),
                 make_cr("secret-ci", repo_name="S", strategy="client-secret")]


def remove(world, client, target, repo, origin="a-ci", **kw):
    return post(world, client, "/manage/accounts/remove-access", ("ns", "forgejo"), ("name", origin), ("target", target), ("repo", repo), **kw)


def test_remove_access_drops_one_repo_and_audits(world, client):
    two_repo_world(world)
    status, page, log = remove(world, client, "forgejo|a-ci", "R2")
    assert status == 200
    assert patches(log) == [("patch", "forgejo", "a-ci", {"repoNames": ["R1"], "repoName": None})]
    assert audits(log) == [(IDENTITY, "Removed repo access", "a-ci → R2")]
    assert "removed 'R2' from 'a-ci'" in text_of(page) and "<h1>a-ci | Access control (IAM)</h1>" in page


def test_remove_access_refuses_the_last_repo(world, client):
    two_repo_world(world)
    _, page, log = remove(world, client, "forgejo|b-ci", "R1")
    assert patches(log) == [] and audits(log) == []
    assert "Delete the integration instead" in text_of(page)


def test_remove_access_refuses_repo_not_covered_unknown_and_non_oidc(world, client):
    two_repo_world(world)
    for target, repo in (("forgejo|a-ci", "Nope"), ("forgejo|ghost-ci", "R1"), ("forgejo|secret-ci", "S")):
        _, _, log = remove(world, client, target, repo)
        assert patches(log) == [] and audits(log) == []


def test_remove_access_validation_and_manager_gate(world, client):
    two_repo_world(world)
    assert post(world, client, "/manage/accounts/remove-access", ("target", "nobar"), ("repo", "R1"))[0] == 400
    assert post(world, client, "/manage/accounts/remove-access", ("target", "forgejo|a-ci"))[0] == 400
    world.managers = ["someone-else@example.test"]
    status, _, log = remove(world, client, "forgejo|a-ci", "R2")
    assert status == 403 and patches(log) == []
    status, _, log = remove(world, client, "forgejo|a-ci", "R2", identity="")
    assert status == 403 and patches(log) == []


def test_remove_access_failure_is_reported_not_raised(world, client):
    two_repo_world(world)
    world.patch_error = "forbidden"
    status, page, log = remove(world, client, "forgejo|a-ci", "R2")
    assert status == 200 and audits(log) == [] and "failed to remove 'R2'" in text_of(page)


def test_remove_access_without_origin_goes_back_to_the_list(world, client):
    two_repo_world(world)
    status, page, _ = post(world, client, "/manage/accounts/remove-access", ("target", "forgejo|a-ci"), ("repo", "R2"))
    assert status == 200 and "<h1>Integrations</h1>" in page


def test_grant_access_returns_to_the_iam_section(world, client):
    two_repo_world(world)
    _, page, _ = post(world, client, "/manage/accounts/grant-access", ("ns", "forgejo"), ("name", "a-ci"),
                      ("target", "forgejo|b-ci"), ("repo", "R1"), ("accessLevel", "read"))
    assert "<h1>a-ci | Access control (IAM)</h1>" in page


# helpers --------------------------------------------------------------------------------------

def test_repos_of_spec_and_spec_without_repo():
    assert ciintegrations.repos_of_spec({"repoName": "A"}) == ["A"]
    assert ciintegrations.repos_of_spec({"repoNames": ["B", "A"], "repoName": "ignored"}) == ["B", "A"]
    assert ciintegrations.repos_of_spec({}) == []
    assert ciintegrations.spec_without_repo({"repoNames": ["B", "A", "C"]}, "A") == {"repoNames": ["B", "C"], "repoName": None}
    assert ciintegrations.spec_without_repo({"repoNames": ["A"]}, "A") is None  # last repo
    assert ciintegrations.spec_without_repo({"repoName": "A"}, "A") is None
    assert ciintegrations.spec_without_repo({"repoNames": ["A", "B"]}, "Z") is None
    assert ciintegrations.spec_without_repo({}, "A") is None


# org repo lookup ------------------------------------------------------------------------------

def reset_lookup(monkeypatch):
    org_repos.clear_cache()
    monkeypatch.setattr(org_repos.time, "sleep", lambda s: None)
    monkeypatch.setattr(github, "installation_token", lambda org: "t0ken")


def test_list_org_repos_pages_flags_and_caches(monkeypatch):
    reset_lookup(monkeypatch)
    calls = []

    def fake_get(url, token):
        calls.append(url)
        assert token == "t0ken"
        if "&page=1" in url:
            return {"total_count": 3, "repositories": [{"name": "b", "archived": True}, {"name": "A", "fork": True}]}
        return {"total_count": 3, "repositories": [{"name": "c"}]}

    monkeypatch.setattr(org_repos, "_get_json", fake_get)
    repos = org_repos.list_org_repos("ITlusions")
    assert [r["name"] for r in repos] == ["A", "b", "c"]
    assert repos[1]["archived"] is True and repos[0]["fork"] is True and repos[2]["archived"] is False
    assert len(calls) == 2
    org_repos.list_org_repos("ITlusions")
    assert len(calls) == 2  # served from the cache


def test_list_org_repos_unreadable_is_none_and_not_hammered(monkeypatch):
    reset_lookup(monkeypatch)
    calls = []

    def boom(url, token):
        calls.append(url)
        raise RuntimeError("no route")

    monkeypatch.setattr(org_repos, "_get_json", boom)
    assert org_repos.list_org_repos("Org") is None
    assert org_repos.list_org_repos("Org") is None
    assert len(calls) == 1


def test_get_json_retries_server_errors_but_not_client_errors(monkeypatch):
    reset_lookup(monkeypatch)
    attempts = []

    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b'{"ok": true}'

    def flaky(req, timeout):
        attempts.append(timeout)
        if len(attempts) < 3:
            raise urllib.error.URLError("temporary failure in name resolution")
        return Resp()

    monkeypatch.setattr(org_repos.urllib.request, "urlopen", flaky)
    assert org_repos._get_json("https://api.github.com/x", "t") == {"ok": True}
    assert len(attempts) == 3 and set(attempts) == {10}

    attempts.clear()

    def forbidden(req, timeout):
        attempts.append(1)
        raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {}, None)

    monkeypatch.setattr(org_repos.urllib.request, "urlopen", forbidden)
    try:
        org_repos._get_json("https://api.github.com/x", "t")
    except urllib.error.HTTPError as e:
        assert e.code == 403
    assert attempts == [1]
