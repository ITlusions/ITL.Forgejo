"""Package discovery: the source side (repo files), catalog matching and the cached background scan.

Two sides, matched by (type, name): what is PUBLISHED in the Forgejo package registry (helm /
container / pypi, see ``forgejo.py``) and what the repos DEFINE in source (Chart.yaml,
Dockerfile, pyproject.toml / setup.py, parsed by ``package_parsers.py``). The published side needs
a Forgejo token only for private packages; the source side needs the GitHub App's
`contents: read` permission and fails closed (with a visible banner) until an org admin approves
it. The scan runs in a background thread and is cached, so the page never blocks on hundreds of
GitHub calls.

Owner-aware: the registry is read for every owner in ``forgejo.package_owners()`` and the source
scan covers every org in ALLOWED_ORGS. Each catalog row carries an ``owner``.
"""

import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

from base.config.settings import ALLOWED_ORGS
from base.services import forgejo
from base.services.credentials import github_app_configured
from base.services.forgejo import fetch_published_packages
from base.services.github import installation_token, list_installation_repos
from base.services.package_parsers import _source_kind, parse_source_file

PACKAGE_SCAN_TTL_SECONDS = 900
PACKAGE_MAX_FILES_PER_REPO = 30
_SOURCE_SKIP_DIRS = {"node_modules", "vendor", ".git", "tests", "test", "examples", "example", "testdata", ".venv", "venv"}

_package_scan = {"at": 0.0, "running": False, "data": None, "started": 0.0, "done": 0, "total": 0}
_package_scan_lock = threading.Lock()


def scan_repo_sources(org: str, repo: str, token: str) -> list:
    """Source packages of one repo; raises on the first GitHub error so the caller can tell
    'App lacks contents: read' apart from 'repo has no packages'."""
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
    tree = forgejo.get_json(f"https://api.github.com/repos/{org}/{repo}/git/trees/HEAD?recursive=1", headers)
    wanted = []
    for node in tree.get("tree", []):
        if node.get("type") != "blob":
            continue
        parts = node["path"].split("/")
        if any(p in _SOURCE_SKIP_DIRS for p in parts[:-1]) or "charts" in parts[:-1] and parts[-1] == "Chart.yaml" and parts.count("charts") > 1:
            continue
        kind = _source_kind(node["path"])
        if kind:
            wanted.append((kind, node["path"]))
    found = []
    raw_headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github.raw+json"}
    for kind, path in wanted[:PACKAGE_MAX_FILES_PER_REPO]:
        req = urllib.request.Request(
            f"https://api.github.com/repos/{org}/{repo}/contents/{urllib.parse.quote(path)}", headers=raw_headers)
        with urllib.request.urlopen(req, timeout=15) as resp:
            text = resp.read(200_000).decode("utf-8", errors="replace")
        pkg = parse_source_file(kind, f"{org}/{repo}", path, text)
        if pkg:
            pkg.update(repo=f"{org}/{repo}", path=path)
            found.append(pkg)
    return found


def fetch_source_packages(progress) -> tuple:
    """(packages, repos_scanned, error). Covers every org in ALLOWED_ORGS, each with its own
    installation token; a failing org is reported and the others are still scanned."""
    packages, scanned, errors = [], 0, []
    if not github_app_configured():
        return [], 0, "GitHub App is not configured yet"
    for org in sorted(ALLOWED_ORGS):
        try:
            token = installation_token(org)
            repos = list_installation_repos(org)
        except Exception as e:  # noqa: BLE001
            errors.append(f"{org}: {e}")
            continue
        progress(total_add=len(repos))

        def one(repo, org=org, token=token):
            try:
                return scan_repo_sources(org, repo, token), None
            except urllib.error.HTTPError as http_error:
                return [], http_error.code
            except Exception as exc:  # noqa: BLE001
                return [], str(exc)
            finally:
                progress(done_add=1)
        with ThreadPoolExecutor(max_workers=8) as pool:
            for found, err in pool.map(one, repos):
                packages += found
                scanned += 1
                if err in (403, 404) and not any("contents: read" in e for e in errors):
                    errors.append(f"GitHub App can't read repository contents (HTTP {err}). Approve the `contents: read` permission "
                                  "on the App's installation, then scan again.")
    return packages, scanned, "; ".join(errors)


def _blank_row(ptype: str, name: str, repo: str, owner: str) -> dict:
    return {"type": ptype, "name": name, "repo": repo, "owner": owner, "path": "", "source_version": "", "detail": "",
            "published_version": "", "versions": 0, "updated": "", "published": False, "source": False}


def build_package_catalog(published: list, source: list) -> list:
    """Match the two sides by (type, name); a container's source name also matches the repo name.
    A published package is one row per registry owner. A source package attaches to the row whose
    owner equals its GitHub org when several owners publish the same name, otherwise to the first."""
    rows = {}
    for p in published:
        owner = p.get("owner", "")
        rows[(p["type"], p["name"].lower().rsplit("/", 1)[-1], owner.lower())] = {
            "type": p["type"], "name": p["name"], "repo": p["repo"], "owner": owner, "path": "", "source_version": "", "detail": "",
            "published_version": p["latest"], "versions": p["versions"], "updated": p["updated"], "published": True, "source": False}

    def candidates(ptype: str, name: str) -> list:
        return [k for k in rows if k[0] == ptype and k[1] == name]

    for s in source:
        org = s["repo"].split("/", 1)[0]
        found = candidates(s["type"], s["name"].lower())
        if not found and s["type"] == "container":
            found = candidates(s["type"], s["repo"].split("/", 1)[-1].lower())
        if found:
            key = next((k for k in found if k[2] == org.lower()), found[0])
            row = rows[key]
        else:
            key = (s["type"], s["name"].lower(), org.lower())
            row = rows.setdefault(key, _blank_row(s["type"], s["name"], s["repo"], org))
        row.update(source=True, path=s["path"], source_version=s["version"], detail=s["detail"], repo=row["repo"] or s["repo"])
    for row in rows.values():
        if row["published"] and row["source"]:
            ahead = row["source_version"] and row["published_version"] and row["source_version"] != row["published_version"] \
                and row["type"] != "container"
            row["status"] = "source-ahead" if ahead else "in-sync"
        else:
            row["status"] = "registry-only" if row["published"] else "source-only"
    return sorted(rows.values(), key=lambda r: (r["type"], r["name"].lower(), r["owner"].lower()))


def github_file_text(org: str, repo: str, path: str) -> str:
    """Text of one file in a repo, or '' when it doesn't exist. Raises on other errors."""
    token = installation_token(org)
    req = urllib.request.Request(
        f"https://api.github.com/repos/{org}/{repo}/contents/{urllib.parse.quote(path)}",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github.raw+json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.read(400_000).decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return ""
        raise


def _now_stamp() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _run_package_scan():
    def progress(total_add=0, done_add=0):
        with _package_scan_lock:
            _package_scan["total"] += total_add
            _package_scan["done"] += done_add
    try:
        published, pub_error = fetch_published_packages()
        source, scanned, src_error = fetch_source_packages(progress)
        data = {"rows": build_package_catalog(published, source), "published_error": pub_error, "source_error": src_error,
                "repos_scanned": scanned, "finished": _now_stamp()}
    except Exception as e:  # noqa: BLE001 - the thread must always finish
        print(f"package scan failed: {e}", flush=True)
        data = {"rows": [], "published_error": f"scan failed: {e}", "source_error": "", "repos_scanned": 0,
                "finished": _now_stamp()}
    with _package_scan_lock:
        _package_scan.update(data=data, at=time.time(), running=False)


def ensure_package_scan(force: bool = False) -> None:
    """Start a background scan when the cache is empty or stale (or forced) and none is running."""
    with _package_scan_lock:
        stale = _package_scan["data"] is None or time.time() - _package_scan["at"] > PACKAGE_SCAN_TTL_SECONDS
        if _package_scan["running"] or not (stale or force):
            return
        _package_scan.update(running=True, started=time.time(), done=0, total=0)
    threading.Thread(target=_run_package_scan, daemon=True).start()
