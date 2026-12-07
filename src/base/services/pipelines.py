"""Pipelines catalog: every workflow of every repository, where its ``uses:`` references point and how
current they are.

Mirrors the Packages scan: a cached background scan (``ensure_pipeline_scan``) that lists the repos of
each org through the GitHub App, reads the workflow files (``.github/workflows`` and
``.forgejo/workflows``) and composite actions, then looks up the tags of every referenced source to
tell current from outdated and to resolve commit SHAs to versions. Parsing lives in
``pipeline_parsers`` and needs no network.

Not covered: registry manifests for ``docker://image@sha256:`` refs. Those resolve only through a
``# vX.Y.Z`` comment next to the ref, otherwise they show as Unresolved.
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
from base.services.github import installation_token, list_installation_repos
from base.services.pipeline_parsers import (
    classify,
    latest_version,
    parse_action,
    parse_workflow,
    version_key,
    workflow_uses,
    worst_status,
)

PIPELINE_SCAN_TTL_SECONDS = 900
MAX_FILES_PER_REPO = 40
MAX_SOURCES = 80
WORKFLOW_DIRS = (".github/workflows/", ".forgejo/workflows/")

_pipeline_scan = {"at": 0.0, "running": False, "data": None, "started": 0.0, "done": 0, "total": 0}
_pipeline_scan_lock = threading.Lock()


def _classify_path(path: str) -> str:
    """'workflow', 'action' or '' for a repo path."""
    name = path.rsplit("/", 1)[-1]
    if path.startswith(WORKFLOW_DIRS) and path.count("/") == 2 and name.endswith((".yml", ".yaml")):
        return "workflow"
    if name in ("action.yml", "action.yaml") and "node_modules" not in path:
        return "action"
    return ""


def _fetch_text(org: str, repo: str, path: str, token: str) -> str:
    req = urllib.request.Request(
        f"https://api.github.com/repos/{org}/{repo}/contents/{urllib.parse.quote(path)}",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github.raw+json"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return resp.read(200_000).decode("utf-8", errors="replace")


def scan_repo_pipelines(org: str, repo: str, token: str) -> dict:
    """Workflows and composite actions of one repo. Raises on a GitHub error so the caller can tell a
    missing ``contents: read`` permission apart from a repo without pipelines."""
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
    tree = forgejo.get_json(f"https://api.github.com/repos/{org}/{repo}/git/trees/HEAD?recursive=1", headers)
    wanted = [(_classify_path(n["path"]), n["path"]) for n in tree.get("tree", []) if n.get("type") == "blob"]
    wanted = [(kind, path) for kind, path in wanted if kind][:MAX_FILES_PER_REPO]
    workflows, actions = [], []
    for kind, path in wanted:
        text = _fetch_text(org, repo, path, token)
        if kind == "workflow":
            workflows.append(parse_workflow(text, path))
        else:
            actions.append(parse_action(text, path))
    return {"repo": f"{org}/{repo}", "workflows": workflows, "actions": actions}


def fetch_source_info(slug: str, token: str) -> dict:
    """Tags of one referenced repo: ``latest`` (highest stable version), ``sha_to_tag`` (commit to the most
    specific version tag on it) and ``tags``. Empty on any error: an unreachable source is shown as Unknown."""
    try:
        tags = forgejo.get_json(f"https://api.github.com/repos/{slug}/tags?per_page=100",
                                {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"})
    except Exception:  # noqa: BLE001
        return {"latest": "", "sha_to_tag": {}, "tags": []}
    names, by_sha = [], {}
    for tag in tags if isinstance(tags, list) else []:
        name, sha = tag.get("name", ""), (tag.get("commit") or {}).get("sha", "")
        names.append(name)
        # the longest version tag on a commit is the most specific (v4.2.2 over v4)
        if sha and version_key(name) and len(name) > len(by_sha.get(sha, "")):
            by_sha[sha] = name
    return {"latest": latest_version(names), "sha_to_tag": by_sha, "tags": names}


def build_pipeline_data(repos: list, source_info: dict) -> dict:
    """Join scanned repos with tag info: every reference gets its status; central sources
    (reusable workflows and composite actions) get their consumers."""
    consumers: dict = {}
    out = []
    for item in repos:
        slug = item["repo"]
        wf_rows = []
        for wf in item["workflows"]:
            refs = []
            for job, use in workflow_uses(wf):
                info = source_info.get(use["repo"]) if use["kind"] not in ("local", "digest", "image") else None
                result = classify(use, info)
                refs.append({**use, "job": job, **result})
                if use["kind"] not in ("local", "image", "digest") and use["repo"] != slug:
                    consumers.setdefault(use["repo"], []).append(
                        {"repo": slug, "workflow": wf["file"], "path": use["path"], "ref": use["ref"],
                         "status": result["status"], "caller": wf["kind"] == "caller"})
            wf_rows.append({**wf, "refs": refs, "status": worst_status(r["status"] for r in refs) if refs else "Current"})
        out.append({"repo": slug, "workflows": wf_rows, "actions": item["actions"],
                    "status": worst_status(w["status"] for w in wf_rows) if wf_rows else "Current"})
    central = {}
    for item in repos:
        reusable = [w["path"] for w in item["workflows"] if w["kind"] == "reusable"]
        actions = [a["path"] or "." for a in item["actions"]]
        if reusable or actions:
            central[item["repo"]] = {"reusable": reusable, "actions": actions,
                                     "latest": source_info.get(item["repo"], {}).get("latest", ""),
                                     "tags": len(source_info.get(item["repo"], {}).get("tags", [])),
                                     "consumers": consumers.get(item["repo"], [])}
    external = {slug: {"latest": source_info.get(slug, {}).get("latest", ""), "consumers": c}
                for slug, c in consumers.items() if slug not in central}
    return {"repos": out, "central": central, "external": external}


def fetch_pipelines(progress) -> tuple:
    """(repos, source_info, repos_scanned, error) across every org in ALLOWED_ORGS."""
    repos, scanned, errors, token = [], 0, [], ""
    if not github_app_configured():
        return [], {}, 0, "GitHub App is not configured yet"
    for org in sorted(ALLOWED_ORGS):
        try:
            token = installation_token(org)
            names = list_installation_repos(org)
        except Exception as e:  # noqa: BLE001
            errors.append(f"{org}: {e}")
            continue
        progress(total_add=len(names))

        def one(name, org=org, token=token):
            try:
                return scan_repo_pipelines(org, name, token), None
            except urllib.error.HTTPError as http_error:
                return None, http_error.code
            except Exception as exc:  # noqa: BLE001
                return None, str(exc)
            finally:
                progress(done_add=1)
        with ThreadPoolExecutor(max_workers=8) as pool:
            for found, err in pool.map(one, names):
                scanned += 1
                if found:
                    repos.append(found)
                if err in (403, 404) and not any("contents: read" in e for e in errors):
                    errors.append(f"GitHub App can't read repository contents (HTTP {err}). Approve the `contents: read` permission "
                                  "on the App's installation, then scan again.")
    wanted = sorted({u["repo"] for r in repos for w in r["workflows"] for _, u in workflow_uses(w)
                     if u["kind"] in ("tag", "sha", "branch") and u["repo"]} |
                    {r["repo"] for r in repos if any(w["kind"] == "reusable" for w in r["workflows"]) or r["actions"]})[:MAX_SOURCES]
    with ThreadPoolExecutor(max_workers=8) as pool:
        infos = list(pool.map(lambda s: fetch_source_info(s, token), wanted))
    return repos, dict(zip(wanted, infos, strict=True)), scanned, "; ".join(errors)


def _now_stamp() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _run_pipeline_scan():
    def progress(total_add=0, done_add=0):
        with _pipeline_scan_lock:
            _pipeline_scan["total"] += total_add
            _pipeline_scan["done"] += done_add
    try:
        repos, info, scanned, error = fetch_pipelines(progress)
        data = {**build_pipeline_data(repos, info), "error": error, "repos_scanned": scanned, "finished": _now_stamp()}
    except Exception as e:  # noqa: BLE001 - the thread must always finish
        print(f"pipeline scan failed: {e}", flush=True)
        data = {"repos": [], "central": {}, "external": {}, "error": f"scan failed: {e}", "repos_scanned": 0,
                "finished": _now_stamp()}
    with _pipeline_scan_lock:
        _pipeline_scan.update(data=data, at=time.time(), running=False)


def ensure_pipeline_scan(force: bool = False) -> None:
    """Start a background scan when the cache is empty or stale (or forced) and none is running."""
    with _pipeline_scan_lock:
        stale = _pipeline_scan["data"] is None or time.time() - _pipeline_scan["at"] > PIPELINE_SCAN_TTL_SECONDS
        if _pipeline_scan["running"] or not (stale or force):
            return
        _pipeline_scan.update(running=True, started=time.time(), done=0, total=0)
    threading.Thread(target=_run_pipeline_scan, daemon=True).start()
