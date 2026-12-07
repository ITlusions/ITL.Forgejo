"""The integrations list: selection and bulk delete, the phase filter, the Re-provision flyout, phone cards."""

import re

from integrations2.support import IDENTITY, audits, deletes, get, make_cr, post, text_of


def world_with_crs(world):
    world.crs = [
        make_cr("itl-website-ci", repo_name="ITL.Website"),
        make_cr("itl-portal-ci", repo_name="ITL.Portal", phase="Failed", message="boom"),
        make_cr("itl-docs-ci", repo_name="ITL.Docs", phase="", audience="", reconciled=""),
        make_cr("gone-ci", repo_name="Gone", annotations={"ci.itl.io/delete-requested": "true"}),
    ]


def test_list_has_checkboxes_bulk_delete_and_counts(world, client):
    world_with_crs(world)
    status, page = get(world, client, "/manage/integrations")
    assert status == 200
    # one checkbox per row, named "item", valued ns|name; plus the select-all box
    assert re.findall(r'name="item" value="([^"]+)" data-bulk-item="ints"', page) == [
        "forgejo|gone-ci", "forgejo|itl-docs-ci", "forgejo|itl-portal-ci", "forgejo|itl-website-ci"]
    assert 'data-bulk-all="ints"' in page
    assert 'data-bulk-action="ints"' in page and 'data-open="bulkDelete"' in page
    assert 'action="/manage/accounts/delete-many"' in page
    assert "Showing <span id=\"ciCount\">4</span> of 4 records." in page


def test_phase_filter_includes_deleting_and_rows_carry_it(world, client):
    world_with_crs(world)
    _, page = get(world, client, "/manage/integrations")
    for phase in ("Ready", "Failed", "Pending", "Deleting"):
        assert f'<option value="{phase}">Phase: {phase}</option>' in page
    assert page.count('data-phase="Deleting"') == 1
    assert page.count('data-phase="Pending"') == 1 and page.count('data-phase="Failed"') == 1


def test_phone_card_labels_and_auth_filter_use_real_strategies(world, client):
    world.crs = [make_cr("a-ci", repo_name="A"), make_cr("b-ci", repo_name="B", strategy="client-secret")]
    _, page = get(world, client, "/manage/integrations")
    assert 'data-label="Repo"' in page and 'data-label="Phase"' in page and 'data-label="Last reconcile"' in page
    assert "Auth: github-oidc" in page and "Auth: client-secret" in page and "Auth: token" not in page


def test_reprovision_button_opens_a_flyout_posting_to_the_existing_route(world, client):
    world_with_crs(world)
    _, page = get(world, client, "/manage/integrations")
    assert 'data-open="reprovisionFlyout"' in page and "Re-provision repos" in page
    flyout = page[page.index('id="reprovisionFlyout"'):]
    assert 'action="/manage/reprovision"' in flyout
    # nothing is fetched from GitHub while rendering the list itself
    assert 'data-src="/manage/integrations/reprovision-repos"' in page
    # the old page keeps working
    assert get(world, client, "/manage/reprovision")[0] == 200


def test_reprovision_fragment_marks_onboarded_and_archived_repos(world, client):
    world.crs = [make_cr("itl-website-ci", repo_name="ITL.Website")]
    world.org_repo_lists = {"ITlusions": [
        {"name": "ITL.Website", "archived": False}, {"name": "Old.Repo", "archived": True}, {"name": "Fresh", "archived": False}]}
    status, fragment = get(world, client, "/manage/integrations/reprovision-repos")
    assert status == 200 and "<html" not in fragment
    assert re.search(r'name="org_repo" value="ITlusions/ITL.Website" disabled>', fragment)
    assert "has integration" in fragment and "archived, skipped" in fragment
    assert re.search(r'name="org_repo" value="ITlusions/Old.Repo" disabled>', fragment)
    assert re.search(r'name="org_repo" value="ITlusions/Fresh">', fragment)
    assert "Select all (3)" in fragment


def test_reprovision_fragment_when_github_is_unreadable_or_empty(world, client):
    _, fragment = get(world, client, "/manage/integrations/reprovision-repos")
    assert "Could not read the repositories of ITlusions" in fragment and "org_repo" not in fragment
    world.org_repo_lists = {"ITlusions": []}
    _, fragment = get(world, client, "/manage/integrations/reprovision-repos")
    assert "list no repositories" in fragment


def test_reprovision_fragment_is_manager_only(world, client):
    world.managers = ["someone-else@example.test"]
    status, _ = get(world, client, "/manage/integrations/reprovision-repos")
    assert status == 403
    assert get(world, client, "/manage/integrations/reprovision-repos", identity="")[0] == 403


# bulk delete ----------------------------------------------------------------------------------

def test_bulk_delete_requests_deletion_and_audits_each(world, client):
    world_with_crs(world)
    status, page, log = post(world, client, "/manage/accounts/delete-many", ("item", "forgejo|itl-website-ci"),
                             ("item", "forgejo|itl-docs-ci"), ("confirm", "2"))
    assert status == 200
    assert deletes(log) == [("delete", "forgejo", "itl-website-ci", IDENTITY), ("delete", "forgejo", "itl-docs-ci", IDENTITY)]
    assert audits(log) == [(IDENTITY, "Requested deletion", "itl-website-ci"), (IDENTITY, "Requested deletion", "itl-docs-ci")]
    assert "deletion requested for 2 integrations: itl-website-ci, itl-docs-ci" in text_of(page)


def test_bulk_delete_needs_the_typed_count(world, client):
    world_with_crs(world)
    for typed in ("", "1", "3", "two", "itl-website-ci"):
        _, page, log = post(world, client, "/manage/accounts/delete-many", ("item", "forgejo|itl-website-ci"),
                            ("item", "forgejo|itl-docs-ci"), ("confirm", typed))
        assert deletes(log) == [] and audits(log) == []
        assert "typed count didn't match the 2 selected - nothing deleted" in text_of(page)


def test_bulk_delete_nothing_selected_and_duplicates(world, client):
    world_with_crs(world)
    _, page, log = post(world, client, "/manage/accounts/delete-many", ("confirm", "0"))
    assert deletes(log) == [] and "nothing selected" in text_of(page)
    _, _, log = post(world, client, "/manage/accounts/delete-many", ("item", "forgejo|itl-docs-ci"), ("item", "forgejo|itl-docs-ci"), ("confirm", "1"))
    assert len(deletes(log)) == 1


def test_bulk_delete_skips_missing_pending_and_failures(world, client):
    world_with_crs(world)
    world.delete_error = None
    _, page, log = post(world, client, "/manage/accounts/delete-many", ("item", "forgejo|gone-ci"), ("item", "forgejo|ghost-ci"),
                        ("item", "forgejo|itl-docs-ci"), ("confirm", "3"))
    assert [d[2] for d in deletes(log)] == ["itl-docs-ci"]
    assert "Skipped" in text_of(page) and "gone-ci" in text_of(page) and "ghost-ci" in text_of(page)
    world.delete_error = "locked"
    _, page, log = post(world, client, "/manage/accounts/delete-many", ("item", "forgejo|itl-website-ci"), ("confirm", "1"))
    assert audits(log) == [] and "locked" in text_of(page)


def test_bulk_delete_is_manager_only(world, client):
    world_with_crs(world)
    world.managers = ["someone-else@example.test"]
    status, _, log = post(world, client, "/manage/accounts/delete-many", ("item", "forgejo|itl-website-ci"), ("confirm", "1"))
    assert status == 403 and deletes(log) == [] and audits(log) == []
    status, _, log = post(world, client, "/manage/accounts/delete-many", ("item", "forgejo|itl-website-ci"), ("confirm", "1"), identity="")
    assert status == 403 and deletes(log) == []


def test_single_delete_still_needs_the_typed_name(world, client):
    world_with_crs(world)
    _, _, log = post(world, client, "/manage/accounts/delete", ("ns", "forgejo"), ("name", "itl-website-ci"), ("confirm", "1"))
    assert deletes(log) == []
    _, _, log = post(world, client, "/manage/accounts/delete", ("ns", "forgejo"), ("name", "itl-website-ci"), ("confirm", "itl-website-ci"))
    assert len(deletes(log)) == 1
