from ops.harness import IDENTITY, assert_same_html
from ops.test_activity import both, check_post

MANAGERS = [IDENTITY, "other@example.test", "team:ITlusions/platform", "Org Owner"]


def test_managers_page(worlds, client):
    for managers in ([IDENTITY], MANAGERS, [IDENTITY, "x'y@example.test"]):
        legacy_out, new_out = both(worlds, client, "/manage/managers", managers=managers)
        assert legacy_out[0] == new_out[0] == 200
        assert_same_html(legacy_out[1], new_out[1])


def test_add_user_lowercases(worlds, client):
    calls = check_post(worlds, client, "/manage/managers/add", "identity=New.Person%40Example.TEST&is_team=", managers=MANAGERS)
    assert calls[0][1][-1] == "new.person@example.test"
    assert calls[1][2:] == ("Added manager", "new.person@example.test")


def test_add_team(worlds, client):
    calls = check_post(worlds, client, "/manage/managers/add", "identity=ITlusions%2Fdevs&is_team=1", managers=MANAGERS)
    assert calls[1][3] == "team:ITlusions/devs"


def test_add_rejections(worlds, client):
    for body in ("identity=&is_team=", "identity=noslash&is_team=1", "identity=OTHER%40example.test"):
        calls = check_post(worlds, client, "/manage/managers/add", body, managers=MANAGERS)
        assert calls == []


def test_sync_owners(worlds, client):
    calls = check_post(worlds, client, "/manage/managers/sync-owners", "", managers=MANAGERS,
                       owners=["NewOwner", "other@example.test"])
    assert calls[1][3] == "1 manager(s) added"
    check_post(worlds, client, "/manage/managers/sync-owners", "", managers=MANAGERS, owners=[])


def test_remove(worlds, client):
    calls = check_post(worlds, client, "/manage/managers/remove", "identity=OTHER%40example.test", managers=MANAGERS)
    assert "other@example.test" not in calls[0][1]
    check_post(worlds, client, "/manage/managers/remove", "identity=team%3Aitlusions%2FPLATFORM", managers=MANAGERS)


def test_remove_rejections(worlds, client):
    assert check_post(worlds, client, "/manage/managers/remove", "identity=nobody", managers=MANAGERS) == []
    assert check_post(worlds, client, "/manage/managers/remove", f"identity={IDENTITY}", managers=[IDENTITY]) == []


def test_add_team_prefix_typed_as_user_is_lowercased_like_legacy(worlds, client):
    calls = check_post(worlds, client, "/manage/managers/add", "identity=team%3AITlusions%2Fplatform", managers=MANAGERS)
    assert calls[1][3] == "team:itlusions/platform"
