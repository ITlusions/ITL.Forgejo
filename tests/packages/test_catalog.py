"""Catalog matching, registry fetch and source scan, with every network call stubbed."""

import io
import threading

import legacy

from base.services import forgejo
from base.services import packages as svc


def pub(ptype, name, latest, owner="ITlusions", repo="", versions=1, updated="2026-12-01T00:00:00Z"):
    return {"type": ptype, "name": name, "latest": latest, "owner": owner, "repo": repo, "versions": versions, "updated": updated}


def src(ptype, name, repo, path="x", version="", detail=""):
    return {"type": ptype, "name": name, "repo": repo, "path": path, "version": version, "detail": detail}


def status_of(rows, ptype, name):
    return next(r["status"] for r in rows if r["type"] == ptype and r["name"] == name)


def test_catalog_statuses():
    published = [pub("helm", "chart-a", "1.0.0"), pub("helm", "chart-b", "1.0.0"), pub("pypi", "only-registry", "3"),
                 pub("container", "img", "latest")]
    source = [src("helm", "chart-a", "ITlusions/a", version="1.0.0"),
              src("helm", "chart-b", "ITlusions/b", version="1.1.0"),
              src("pypi", "only-source", "ITlusions/p", version="0.1"),
              src("container", "img", "ITlusions/img", version="")]
    rows = svc.build_package_catalog(published, source)
    assert status_of(rows, "helm", "chart-a") == "in-sync"
    assert status_of(rows, "helm", "chart-b") == "source-ahead"
    assert status_of(rows, "pypi", "only-registry") == "registry-only"
    assert status_of(rows, "pypi", "only-source") == "source-only"
    # containers carry no source version, so they are never "ahead"
    assert status_of(rows, "container", "img") == "in-sync"
    assert [(r["type"], r["name"]) for r in rows] == sorted((r["type"], r["name"].lower()) for r in rows)


def test_container_source_matches_registry_by_repo_name_and_namespaced_name():
    published = [pub("container", "ITlusions/webhook-receiver", "1")]
    rows = svc.build_package_catalog(published, [src("container", "images", "ITlusions/webhook-receiver")])
    assert len(rows) == 1 and rows[0]["source"] and rows[0]["published"]


def test_catalog_matches_legacy_for_single_owner():
    m = legacy.load()
    published = [pub("helm", "chart-a", "1.0.0", repo="ITlusions/a"), pub("pypi", "lib", "2", versions=4),
                 pub("container", "ITlusions/img", "9")]
    source = [src("helm", "chart-a", "ITlusions/a", "charts/a/Chart.yaml", "1.1.0"), src("pypi", "new", "ITlusions/n", "pyproject.toml", "0.1"),
              src("container", "x", "ITlusions/img", "Dockerfile", detail="base alpine:3")]
    new_rows = svc.build_package_catalog(published, source)
    old_rows = m.build_package_catalog([{k: v for k, v in p.items() if k != "owner"} for p in published], source)
    assert [{k: v for k, v in r.items() if k != "owner"} for r in new_rows] == old_rows


def test_same_name_in_two_owners_is_two_rows_and_source_follows_its_org():
    published = [pub("helm", "shared", "1.0.0", owner="ITlusions"), pub("helm", "shared", "2.0.0", owner="Other")]
    rows = svc.build_package_catalog(published, [src("helm", "shared", "Other/shared", "Chart.yaml", "2.0.0")])
    by_owner = {r["owner"]: r for r in rows}
    assert by_owner["Other"]["status"] == "in-sync" and by_owner["Other"]["source"]
    assert by_owner["ITlusions"]["status"] == "registry-only"


def test_source_only_row_takes_its_org_as_owner_and_unmatched_org_falls_back_to_first_owner():
    rows = svc.build_package_catalog([pub("pypi", "lib", "1")], [src("pypi", "fresh", "OrgB/fresh"), src("pypi", "lib", "OrgB/lib", version="1")])
    assert {r["name"]: r["owner"] for r in rows} == {"fresh": "OrgB", "lib": "ITlusions"}


def test_package_owners_configuration(monkeypatch):
    monkeypatch.delenv("FORGEJO_PACKAGES_OWNERS", raising=False)
    monkeypatch.delenv("FORGEJO_PACKAGES_OWNER", raising=False)
    assert forgejo.package_owners() == ["ITlusions"]  # OWNER_ORG default
    monkeypatch.setenv("FORGEJO_PACKAGES_OWNER", "Legacy")
    assert forgejo.package_owners() == ["Legacy"]
    monkeypatch.setenv("FORGEJO_PACKAGES_OWNERS", " A, B ,a,,C")
    assert forgejo.package_owners() == ["A", "B", "C"]


def make_registry(monkeypatch, per_owner, fail=()):
    calls = []

    def fake_get_json(url, headers, timeout=15):
        calls.append(url)
        owner = url.split("/api/v1/packages/")[1].split("?")[0]
        ptype = url.split("type=")[1].split("&")[0]
        if (owner, ptype) in fail:
            raise OSError("boom")
        return per_owner.get(owner, {}).get(ptype, [])
    monkeypatch.setattr(forgejo, "get_json", fake_get_json)
    return calls


def test_fetch_published_groups_versions_and_matches_legacy(monkeypatch):
    m = legacy.load()
    data = {"ITlusions": {"helm": [
        {"name": "chart", "version": "1.0.0", "created_at": "2026-01-01T00:00:00Z", "repository": {"full_name": "ITlusions/chart"}},
        {"name": "Chart", "version": "1.1.0", "created_at": "2026-02-01T00:00:00Z"}],
        "pypi": [{"name": "lib", "version": "2", "created_at": "2026-03-01T00:00:00Z"}]}}
    make_registry(monkeypatch, data)
    monkeypatch.setattr(m, "_get_json", lambda url, headers, timeout=15: data["ITlusions"].get(url.split("type=")[1].split("&")[0], []))
    new_pkgs, new_err = forgejo.fetch_published_packages()
    old_pkgs, old_err = m.fetch_published_packages()
    assert new_err == old_err == ""
    assert [{k: v for k, v in p.items() if k != "owner"} for p in new_pkgs] == old_pkgs
    chart = next(p for p in new_pkgs if p["type"] == "helm")
    assert chart["versions"] == 2 and chart["latest"] == "1.1.0" and chart["repo"] == "ITlusions/chart"


def test_fetch_published_paginates(monkeypatch):
    page_one = [{"name": f"p{i}", "version": "1", "created_at": "2026-01-01T00:00:00Z"} for i in range(50)]
    seen = []

    def fake(url, headers, timeout=15):
        seen.append(url)
        if "type=helm" not in url:
            return []
        return page_one if url.endswith("page=1") else [{"name": "last", "version": "1", "created_at": ""}]
    monkeypatch.setattr(forgejo, "get_json", fake)
    pkgs, err = forgejo.fetch_published_packages()
    assert len(pkgs) == 51 and err == ""
    assert any(u.endswith("type=helm&limit=50&page=2") for u in seen)


def test_fetch_published_multi_owner_and_errors(monkeypatch):
    monkeypatch.setenv("FORGEJO_PACKAGES_OWNERS", "A,B")
    data = {"A": {"helm": [{"name": "x", "version": "1", "created_at": "2026-01-01T00:00:00Z"}]},
            "B": {"helm": [{"name": "x", "version": "2", "created_at": "2026-01-01T00:00:00Z"}]}}
    make_registry(monkeypatch, data, fail={("B", "pypi")})
    pkgs, err = forgejo.fetch_published_packages()
    assert sorted((p["owner"], p["latest"]) for p in pkgs) == [("A", "1"), ("B", "2")]
    assert "Forgejo packages (B/pypi): boom" in err and "no token configured" in err


def test_fetch_published_single_owner_error_keeps_last_failure_only(monkeypatch):
    make_registry(monkeypatch, {}, fail={("ITlusions", "helm"), ("ITlusions", "pypi")})
    _pkgs, err = forgejo.fetch_published_packages()
    assert err.startswith("Forgejo packages (pypi): boom") and "helm" not in err


def test_fetch_package_files_uses_owner(monkeypatch):
    urls = []
    monkeypatch.setattr(forgejo, "get_json", lambda url, headers, timeout=15: urls.append(url) or [{"name": "f.whl"}])
    files, err = forgejo.fetch_package_files("pypi", "my lib", "1.0/x", "OrgB")
    assert files == [{"name": "f.whl"}] and err == ""
    assert urls[0].endswith("/api/v1/packages/OrgB/pypi/my%20lib/1.0%2Fx/files")
    forgejo.fetch_package_files("pypi", "lib", "1")
    assert "/api/v1/packages/ITlusions/pypi/lib/1/files" in urls[1]


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_scan_repo_sources_reads_only_wanted_files(monkeypatch):
    tree = {"tree": [
        {"type": "blob", "path": "charts/app/Chart.yaml"},
        {"type": "blob", "path": "tests/Dockerfile"},               # skipped directory
        {"type": "blob", "path": "charts/a/charts/b/Chart.yaml"},   # nested subchart
        {"type": "blob", "path": "Dockerfile"},
        {"type": "blob", "path": "README.md"},
        {"type": "tree", "path": "charts"}]}
    monkeypatch.setattr(forgejo, "get_json", lambda url, headers, timeout=15: tree)
    bodies = {"charts/app/Chart.yaml": "name: app\nversion: 1.0\n", "Dockerfile": "FROM alpine:3\nUSER 1\n"}
    fetched = []

    def fake_urlopen(req, timeout=15):
        path = req.full_url.split("/contents/")[1]
        fetched.append(path)
        return FakeResponse(bodies[path].encode())
    monkeypatch.setattr(svc.urllib.request, "urlopen", fake_urlopen)
    found = svc.scan_repo_sources("OrgA", "repo", "tok")
    assert sorted(fetched) == ["Dockerfile", "charts/app/Chart.yaml"]
    assert {(p["type"], p["name"], p["repo"]) for p in found} == {("helm", "app", "OrgA/repo"), ("container", "repo", "OrgA/repo")}


def test_fetch_source_packages_covers_every_allowed_org(monkeypatch):
    monkeypatch.setattr(svc, "ALLOWED_ORGS", {"OrgA", "OrgB", "OrgC"})
    monkeypatch.setattr(svc, "github_app_configured", lambda: True)

    def token(org):
        if org == "OrgC":
            raise RuntimeError("no installation")
        return "t-" + org
    monkeypatch.setattr(svc, "installation_token", token)
    monkeypatch.setattr(svc, "list_installation_repos", lambda org: [f"{org}-r1", f"{org}-r2"])
    monkeypatch.setattr(svc, "scan_repo_sources",
                        lambda org, repo, tok: [{"type": "helm", "name": repo, "version": "1", "detail": "", "repo": f"{org}/{repo}", "path": "Chart.yaml", "tok": tok}])
    progress = {"total": 0, "done": 0}

    def track(total_add=0, done_add=0):
        progress["total"] += total_add
        progress["done"] += done_add
    packages, scanned, error = svc.fetch_source_packages(track)
    assert scanned == 4 and progress == {"total": 4, "done": 4}
    assert sorted(p["repo"] for p in packages) == ["OrgA/OrgA-r1", "OrgA/OrgA-r2", "OrgB/OrgB-r1", "OrgB/OrgB-r2"]
    assert {p["tok"] for p in packages if p["repo"].startswith("OrgB")} == {"t-OrgB"}
    assert error == "OrgC: no installation"


def test_fetch_source_packages_contents_permission_error(monkeypatch):
    import urllib.error
    monkeypatch.setattr(svc, "ALLOWED_ORGS", {"OrgA"})
    monkeypatch.setattr(svc, "github_app_configured", lambda: True)
    monkeypatch.setattr(svc, "installation_token", lambda org: "t")
    monkeypatch.setattr(svc, "list_installation_repos", lambda org: ["r1", "r2"])

    def deny(org, repo, tok):
        raise urllib.error.HTTPError("u", 403, "Forbidden", {}, io.BytesIO(b""))
    monkeypatch.setattr(svc, "scan_repo_sources", deny)
    packages, scanned, error = svc.fetch_source_packages(lambda **kw: None)
    assert packages == [] and scanned == 2
    assert error.count("contents: read") == 1 and "HTTP 403" in error


def test_fetch_source_packages_without_app(monkeypatch):
    monkeypatch.setattr(svc, "github_app_configured", lambda: False)
    assert svc.fetch_source_packages(lambda **kw: None) == ([], 0, "GitHub App is not configured yet")


def test_run_package_scan_stores_catalog_with_owner(monkeypatch):
    monkeypatch.setattr(svc, "fetch_published_packages", lambda: ([pub("helm", "c", "1")], ""))
    monkeypatch.setattr(svc, "fetch_source_packages", lambda progress: ([src("helm", "c", "ITlusions/c", "Chart.yaml", "1")], 5, ""))
    monkeypatch.setattr(svc, "_package_scan", {"at": 0.0, "running": True, "data": None, "started": 0.0, "done": 0, "total": 0})
    svc._run_package_scan()
    data = svc._package_scan["data"]
    assert data["repos_scanned"] == 5 and data["rows"][0]["status"] == "in-sync" and data["rows"][0]["owner"] == "ITlusions"
    assert svc._package_scan["running"] is False


def test_run_package_scan_survives_failure(monkeypatch):
    def boom():
        raise RuntimeError("down")
    monkeypatch.setattr(svc, "fetch_published_packages", boom)
    monkeypatch.setattr(svc, "_package_scan", {"at": 0.0, "running": True, "data": None, "started": 0.0, "done": 0, "total": 0})
    svc._run_package_scan()
    assert svc._package_scan["data"]["published_error"] == "scan failed: down"


def test_ensure_package_scan_starts_one_thread_only(monkeypatch):
    started = []
    monkeypatch.setattr(svc, "_run_package_scan", lambda: started.append(1))
    monkeypatch.setattr(svc, "_package_scan", {"at": 0.0, "running": False, "data": None, "started": 0.0, "done": 0, "total": 0})
    svc.ensure_package_scan()
    svc.ensure_package_scan()  # running flag set by the first call
    for t in threading.enumerate():
        if t.daemon:
            t.join(1)
    assert started == [1]
    assert svc._package_scan["running"] is True
