"""Package detail pages: stored-reference comparison for each package type and failure mode."""

import urllib.parse

import pytest

from . import test_parsers as samples
from .support import HEADERS, normalize_quotes, row, scan_data, set_scan, snap

LAST_PUBLISHED = "2026-12-01T10:00:00Z"


def container_row(**kw):
    return row("container", "webhook-receiver", "in-sync", path="images/webhook-receiver/Dockerfile", published=True, source=True,
               published_version="1.4.0", versions=7, updated=LAST_PUBLISHED, **kw)


def helm_row(**kw):
    return row("helm", "itl-forgejo", "source-ahead", path="charts/itl-forgejo/Chart.yaml", published=True, source=True,
               published_version="0.9.0", source_version="0.10.0", versions=12, updated=LAST_PUBLISHED, **kw)


def python_row(**kw):
    fields = {"path": "lib/pyproject.toml", "published": True, "source": True, "published_version": "2.0.1",
              "source_version": "2.0.1", "versions": 3, "updated": LAST_PUBLISHED}
    return row("pypi", "itl-cli", kw.pop("status", "in-sync"), **{**fields, **kw})


FILES = [{"name": "itl_cli-2.0.1-py3-none-any.whl", "size": 20480, "sha256": "a" * 64},
         {"name": "itl-cli-2.0.1.tar.gz", "size": "1024", "md5": "b" * 32},
         {"name": "itl_cli-2.0.1-cp313-cp313-linux_x86_64.whl", "size": 5, "sha256": ""},
         {"name": "notes.txt"}]


def stub_sources(monkeypatch, files, package_files=(FILES, ""), error=None):
    """Fixed repo file contents and registry file listing."""
    import base.services.forgejo
    import base.services.packages as svc

    def github_file_text(org, repo, path):
        if error:
            raise RuntimeError(error)
        return files.get(path, "")
    fetch_files = lambda ptype, name, version, *owner: package_files
    monkeypatch.setattr(svc, "github_file_text", github_file_text)
    monkeypatch.setattr(base.services.forgejo, "fetch_package_files", fetch_files)


def detail_path(r):
    return f'/manage/packages/detail?type={r["type"]}&name={urllib.parse.quote(r["name"], safe="")}'


def assert_matches_reference(client, path, status=200):
    response = client.get(path, headers=HEADERS)
    assert response.status_code == status
    new_body = response.get_data(as_text=True)
    snap.check(normalize_quotes(new_body), html=True)
    return new_body


CASES = {
    "container": (container_row(), {"images/webhook-receiver/Dockerfile": samples.DOCKERFILE}),
    "container_no_from": (container_row(), {"images/webhook-receiver/Dockerfile": "# nothing\n"}),
    "container_empty_stage": (container_row(), {"images/webhook-receiver/Dockerfile": "FROM alpine:3\nUSER 1\nHEALTHCHECK CMD true\n"}),
    "helm": (helm_row(), {"charts/itl-forgejo/Chart.yaml": samples.CHART, "charts/itl-forgejo/Chart.lock": samples.LOCK,
                          "charts/itl-forgejo/values.yaml": samples.VALUES}),
    "helm_bare": (helm_row(), {"charts/itl-forgejo/Chart.yaml": "name: bare\nversion: 1\n"}),
    "helm_long_values": (helm_row(), {"charts/itl-forgejo/Chart.yaml": samples.CHART,
                                      "charts/itl-forgejo/values.yaml": "\n".join(f"key{i}: {i}" for i in range(650))}),
    "python": (python_row(), {"lib/pyproject.toml": samples.PYPROJECT}),
    "python_setup_py": (python_row(path="setup.py"), {"setup.py": samples.SETUP_PY}),
}


@pytest.mark.parametrize("case", CASES)
def test_detail_matches_reference(monkeypatch, client, case):
    package, files = CASES[case]
    set_scan(monkeypatch, scan_data([package]))
    stub_sources(monkeypatch, files)
    body = assert_matches_reference(client, detail_path(package))
    assert package["name"] in body


def test_container_detail_content(monkeypatch, client):
    package, files = CASES["container"]
    set_scan(monkeypatch, scan_data([package]))
    stub_sources(monkeypatch, files)
    body = client.get(detail_path(package), headers=HEADERS).get_data(as_text=True)
    assert "<svg" in body and "Build stages" in body
    assert "No USER instruction in the final stage" in body and "ADD from a URL" in body
    assert "Layers (final / all stages)" in body


def test_python_detail_without_registry_files(monkeypatch, client):
    package, files = CASES["python"]
    set_scan(monkeypatch, scan_data([package]))
    stub_sources(monkeypatch, files, package_files=([], "HTTP 404"))
    body = assert_matches_reference(client, detail_path(package))
    assert "unavailable: HTTP 404" in body


def test_python_detail_unpublished_has_no_files_card(monkeypatch, client):
    package = python_row(published=False, published_version="", status="source-only", versions=0, updated="")
    set_scan(monkeypatch, scan_data([package]))
    stub_sources(monkeypatch, {"lib/pyproject.toml": samples.PYPROJECT})
    body = assert_matches_reference(client, detail_path(package))
    assert "Published files" not in body


def test_python_detail_lists_no_files(monkeypatch, client):
    package, files = CASES["python"]
    set_scan(monkeypatch, scan_data([package]))
    stub_sources(monkeypatch, files, package_files=([], ""))
    assert "unavailable: none listed" in assert_matches_reference(client, detail_path(package))


@pytest.mark.parametrize("error", ["HTTP Error 403: Forbidden", "timed out"])
def test_detail_source_read_error(monkeypatch, client, error):
    package, _ = CASES["helm"]
    set_scan(monkeypatch, scan_data([package]))
    stub_sources(monkeypatch, {}, error=error)
    body = assert_matches_reference(client, detail_path(package))
    assert "Could not read the source file" in body
    assert ("needs the `contents: read` permission" in body) == ("403" in error)


def test_registry_only_package_has_no_structure(monkeypatch, client):
    package = row("pypi", "itl-cli", "registry-only", published=True, published_version="2.0.1", versions=3, updated=LAST_PUBLISHED)
    set_scan(monkeypatch, scan_data([package]))
    body = assert_matches_reference(client, detail_path(package))
    assert "exists only in the registry" in body


def test_source_without_repo_has_no_structure(monkeypatch, client):
    package = row("helm", "orphan", "source-only", repo="", path="Chart.yaml", source=True, source_version="1.0.0")
    set_scan(monkeypatch, scan_data([package]))
    assert "exists only in the registry" in assert_matches_reference(client, detail_path(package))


def test_unknown_package_is_404(monkeypatch, client):
    set_scan(monkeypatch, scan_data([container_row()]))
    body = assert_matches_reference(client, "/manage/packages/detail?type=helm&name=nope", status=404)
    assert "isn&#39;t in the latest scan" in body or "isn't in the latest scan" in body


def test_detail_before_first_scan_is_404(monkeypatch, client):
    set_scan(monkeypatch, None)
    assert_matches_reference(client, "/manage/packages/detail?type=helm&name=x", status=404)


def test_name_lookup_is_case_insensitive(monkeypatch, client):
    package, files = CASES["helm"]
    set_scan(monkeypatch, scan_data([package]))
    stub_sources(monkeypatch, files)
    assert_matches_reference(client, "/manage/packages/detail?type=helm&name=ITL-Forgejo")


def test_detail_without_query_is_plain_404(client):
    response = client.get("/manage/packages/detail", headers=HEADERS)
    assert response.status_code == 404 and response.get_data(as_text=True) == "not found"


def test_detail_requires_identity(client):
    assert client.get("/manage/packages/detail?type=helm&name=x").status_code == 403


def test_detail_picks_row_by_owner_and_reads_files_for_that_owner(monkeypatch, client):
    import base.services.forgejo
    import base.services.packages as svc
    mine = python_row(owner="ITlusions", published_version="1.0.0")
    other = python_row(owner="Other", repo="Other/itl-cli", published_version="9.9.9")
    set_scan(monkeypatch, scan_data([mine, other]))
    monkeypatch.setattr(svc, "github_file_text", lambda org, repo, path: samples.PYPROJECT)
    asked = []
    monkeypatch.setattr(base.services.forgejo, "fetch_package_files",
                        lambda ptype, name, version, owner="": asked.append((owner, version)) or ([], ""))
    body = client.get("/manage/packages/detail?type=pypi&name=itl-cli&owner=other", headers=HEADERS).get_data(as_text=True)
    assert asked == [("Other", "9.9.9")]
    assert "9.9.9" in body and "<dt>Owner</dt><dd>Other</dd>" in body
