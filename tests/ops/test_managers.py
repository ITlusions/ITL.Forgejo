from ops.harness import IDENTITY, check_html
from ops.test_activity import check_post, get_page

MANAGERS = [IDENTITY, "other@example.test", "team:ITlusions/platform", "Org Owner"]


def test_managers_page(world, client):
    for managers in ([IDENTITY], MANAGERS, [IDENTITY, "x'y@example.test"]):
        status, text = get_page(world, client, "/manage/managers", managers=managers)
        assert status == 200
        check_html(text)


def test_add_user_lowercases(world, client):
    calls = check_post(world, client, "/manage/managers/add", "identity=New.Person%40Example.TEST&is_team=", managers=MANAGERS)
    assert calls[0][1][-1] == "new.person@example.test"
    assert calls[1][2:] == ("Added manager", "new.person@example.test")


def test_add_team(world, client):
    calls = check_post(world, client, "/manage/managers/add", "identity=ITlusions%2Fdevs&is_team=1", managers=MANAGERS)
    assert calls[1][3] == "team:ITlusions/devs"


def test_add_rejections(world, client):
    for body in ("identity=&is_team=", "identity=noslash&is_team=1", "identity=OTHER%40example.test"):
        calls = check_post(world, client, "/manage/managers/add", body, managers=MANAGERS)
        assert calls == []


def test_sync_owners(world, client):
    calls = check_post(world, client, "/manage/managers/sync-owners", "", managers=MANAGERS,
                       owners=["NewOwner", "other@example.test"])
    assert calls[1][3] == "1 manager(s) added"
    check_post(world, client, "/manage/managers/sync-owners", "", managers=MANAGERS, owners=[])


def test_remove(world, client):
    calls = check_post(world, client, "/manage/managers/remove", "identity=OTHER%40example.test", managers=MANAGERS)
    assert "other@example.test" not in calls[0][1]
    check_post(world, client, "/manage/managers/remove", "identity=team%3Aitlusions%2FPLATFORM", managers=MANAGERS)


def test_remove_rejections(world, client):
    assert check_post(world, client, "/manage/managers/remove", "identity=nobody", managers=MANAGERS) == []
    assert check_post(world, client, "/manage/managers/remove", f"identity={IDENTITY}", managers=[IDENTITY]) == []


def test_add_team_prefix_typed_as_user_is_lowercased(world, client):
    calls = check_post(world, client, "/manage/managers/add", "identity=team%3AITlusions%2Fplatform", managers=MANAGERS)
    assert calls[1][3] == "team:itlusions/platform"
