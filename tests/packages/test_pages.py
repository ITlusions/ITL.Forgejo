"""Catalog page: stored-reference comparison plus the new owner behaviour."""

import pytest

from .support import (
    HEADERS,
    normalize_quotes,
    row,
    scan_data,
    set_scan,
    snap,
    typical_rows,
)

CASES = {
    "typical": {"data": scan_data(typical_rows())},
    "empty": {"data": scan_data([], repos_scanned=0)},
    "first_scan": {"data": None, "done": 2, "total": 0},
    "first_scan_counts": {"data": None, "done": 2, "total": 9},
    "rescanning": {"data": scan_data(typical_rows()), "running": True, "done": 4, "total": 10},
    "errors": {"data": scan_data(typical_rows(), published_error="Forgejo packages (helm): HTTP 401 - no token configured",
                                   source_error="GitHub App can't read repository contents (HTTP 403).")},
    "long_names": {"data": scan_data([row("helm", "x" * 120, "registry-only", repo="ITlusions/" + "y" * 80, published=True,
                                           published_version="1.0.0-rc.1+build", versions=1, updated="2026-12-06T11:59:30Z")])},
    "markup_in_names": {"data": scan_data([row("pypi", "<b>evil</b>&co", "source-only", repo="ITlusions/a&b", path="a<b>/pyproject.toml",
                                                source=True, source_version="1<2", detail="base <x>")])},
}
QUERIES = ["", "?type=helm", "?status=source-only", "?q=forgejo", "?q=nothing-matches", "?type=pypi&status=registry-only&q=cli"]


@pytest.mark.parametrize("name", CASES)
@pytest.mark.parametrize("query", QUERIES)
def test_catalog_page_matches_reference(monkeypatch, client, name, query):
    case = CASES[name]
    set_scan(monkeypatch, case["data"], case.get("running", False), case.get("done", 0), case.get("total", 0))
    path = "/manage/packages" + query
    response = client.get(path, headers=HEADERS)
    assert response.status_code == 200
    new_body = response.get_data(as_text=True)
    snap.check(normalize_quotes(new_body), html=True)


def test_catalog_requires_identity(client):
    assert client.get("/manage/packages").status_code == 403


def test_catalog_page_for_non_manager_is_refused(monkeypatch, client):
    import base.portal
    monkeypatch.setattr(base.portal, "read_managers", lambda: ["someone@else.nl"])
    assert client.get("/manage/packages", headers=HEADERS).status_code == 403


def two_owner_rows():
    return [row("helm", "shared", "in-sync", owner="ITlusions", path="Chart.yaml", published=True, source=True,
                published_version="1.0.0", source_version="1.0.0", versions=2, updated="2026-12-01T00:00:00Z"),
            row("helm", "shared", "registry-only", owner="Other", repo="Other/shared", published=True,
                published_version="2.0.0", versions=1, updated="2026-12-02T00:00:00Z"),
            row("pypi", "lib", "source-only", owner="Other", repo="Other/lib", path="pyproject.toml", source=True)]


def test_single_owner_hides_owner_column_and_chips(monkeypatch, client):
    set_scan(monkeypatch, scan_data(typical_rows()))
    body = client.get("/manage/packages", headers=HEADERS).get_data(as_text=True)
    assert "<th>Owner</th>" not in body and "All owners" not in body
    assert "&owner=" not in body


def test_multi_owner_shows_column_chips_and_filters(monkeypatch, client):
    set_scan(monkeypatch, scan_data(two_owner_rows()))
    body = client.get("/manage/packages", headers=HEADERS).get_data(as_text=True)
    assert "<th>Owner</th>" in body and "All owners" in body
    assert 'href="/manage/packages?owner=Other"' in body and "3 of 3 packages" in body
    assert "&owner=ITlusions" in body  # detail links disambiguate same-named packages

    filtered = client.get("/manage/packages?owner=other&type=helm", headers=HEADERS).get_data(as_text=True)
    assert "1 of 3 packages" in filtered
    assert '<input type="hidden" name="owner" value="other">' in filtered
    # the owner filter is case-insensitive, so the chip for Other is active
    assert 'pill pill-green" href="/manage/packages?type=helm&amp;owner=Other"' in filtered
    # chips keep the other filters
    assert 'href="/manage/packages?type=helm"' in filtered


def test_multi_owner_empty_table_colspan(monkeypatch, client):
    set_scan(monkeypatch, scan_data(two_owner_rows()))
    body = client.get("/manage/packages?q=zzz", headers=HEADERS).get_data(as_text=True)
    assert 'colspan="9"' in body
