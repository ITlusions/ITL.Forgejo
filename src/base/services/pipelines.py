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

import http.client
import json
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

from base.config.settings import ALLOWED_ORGS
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
MAX_SCAN_WORKERS = 4  # bounded: each worker holds one keep-alive connection
MAX_FAILURES_SHOWN = 5
HTTP_ATTEMPTS = 4
HTTP_BACKOFF_SECONDS = 0.5
HTTP_TIMEOUT_SECONDS = 15
RATE_LIMIT_FLOOR = 5  # stop below this many remaining calls so other portal features keep working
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


class GithubError(Exception):
    """A non-success GitHub answer (or an exhausted retry budget: ``status`` 0)."""

    def __init__(self, status: int, message: str = "", rate_limited: bool = False):
        super().__init__(f"HTTP {status}: {message}" if status else message)
        self.status, self.rate_limited = status, rate_limited


class RateGuard:
    """Shared across the scan threads: flips once GitHub reports the hourly budget (nearly) spent."""

    def __init__(self, floor: int = RATE_LIMIT_FLOOR):
        self.floor, self.hit, self._lock = floor, False, threading.Lock()

    def note(self, headers) -> None:
        raw = headers.get("X-RateLimit-Remaining") if headers else None
        if raw is not None and raw.isdigit() and int(raw) <= self.floor:
            with self._lock:
                self.hit = True


class GithubClient:
    """Tiny GitHub REST client: one keep-alive connection per thread (a fresh connection costs a DNS
    lookup and the cluster resolver is fragile), retries with backoff on DNS/connection errors and 5xx,
    and rate-limit awareness. ``scheme``/``host``/``port`` are parameters so tests can aim at a local server."""

    def __init__(self, token: str, host: str = "api.github.com", port: int = 443, scheme: str = "https",
                 guard: RateGuard | None = None, attempts: int = HTTP_ATTEMPTS, backoff: float = HTTP_BACKOFF_SECONDS,
                 sleep=time.sleep):
        self.token, self.host, self.port, self.scheme = token, host, port, scheme
        self.guard, self.attempts, self.backoff, self.sleep = guard or RateGuard(), attempts, backoff, sleep
        self._local = threading.local()

    def _connection(self) -> http.client.HTTPConnection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            cls = http.client.HTTPSConnection if self.scheme == "https" else http.client.HTTPConnection
            conn = self._local.conn = cls(self.host, self.port, timeout=HTTP_TIMEOUT_SECONDS)
        return conn

    def _drop(self) -> None:
        conn = getattr(self._local, "conn", None)
        self._local.conn = None
        if conn is not None:
            conn.close()

    def get(self, path: str, accept: str = "application/vnd.github+json", limit: int = 0) -> bytes:
        """Body of a 2xx answer. Raises GithubError for anything else once retries are spent."""
        headers = {"Authorization": f"Bearer {self.token}", "Accept": accept, "User-Agent": "itl-forgejo-portal"}
        last = ""
        for attempt in range(self.attempts):
            if attempt:
                self.sleep(self.backoff * 2 ** (attempt - 1))
            try:
                conn = self._connection()
                conn.request("GET", path, headers=headers)
                resp = conn.getresponse()
                body = resp.read(limit) if limit else resp.read()
                if limit:
                    resp.close()
            except (OSError, http.client.HTTPException) as exc:  # includes socket.gaierror and timeouts
                self._drop()
                last = f"{type(exc).__name__}: {exc}"
                continue
            self.guard.note(resp.headers)
            if resp.status >= 500:
                self._drop()
                last = f"HTTP {resp.status}"
                continue
            if resp.status < 300:
                return body
            exhausted = resp.getheader("X-RateLimit-Remaining") == "0" or resp.status == 429
            if exhausted:
                self.guard.hit = True
            raise GithubError(resp.status, body[:200].decode("utf-8", errors="replace"),
                              rate_limited=exhausted and resp.status in (403, 429))
        raise GithubError(0, f"no answer after {self.attempts} attempts ({last})")

    def get_json(self, path: str):
        return json.loads(self.get(path))


def scan_repo_pipelines(client: GithubClient, org: str, repo: str) -> dict:
    """Workflows and composite actions of one repo. Raises GithubError so the caller can tell a missing
    ``contents: read`` permission apart from a repo without pipelines. One trees call lists every path;
    a repo without workflow files or actions costs no further call."""
    tree = client.get_json(f"/repos/{org}/{repo}/git/trees/HEAD?recursive=1")
    wanted = [(_classify_path(n["path"]), n["path"]) for n in tree.get("tree", []) if n.get("type") == "blob"]
    wanted = [(kind, path) for kind, path in wanted if kind][:MAX_FILES_PER_REPO]
    workflows, actions = [], []
    for kind, path in wanted:
        text = client.get(f"/repos/{org}/{repo}/contents/{urllib.parse.quote(path)}",
                          accept="application/vnd.github.raw+json", limit=200_000).decode("utf-8", errors="replace")
        if kind == "workflow":
            workflows.append(parse_workflow(text, path))
        else:
            actions.append(parse_action(text, path))
    return {"repo": f"{org}/{repo}", "workflows": workflows, "actions": actions}


def fetch_source_info(slug: str, client: GithubClient) -> dict:
    """Tags of one referenced repo: ``latest`` (highest stable version), ``sha_to_tag`` (commit to the most
    specific version tag on it) and ``tags``. Empty on any error: an unreachable source is shown as Unknown."""
    try:
        tags = client.get_json(f"/repos/{slug}/tags?per_page=100")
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


def summarize_failures(failures: list, scanned: int, rate_limited: bool) -> dict:
    """Report fields for the page. ``failures`` is a list of (repo, status, reason). The permission banner
    (``error``) shows only when most repos failed with 403: one 404 or a single forbidden repo is not
    a missing installation permission."""
    forbidden = sum(1 for _, status, _ in failures if status == 403)
    error = ""
    if scanned and forbidden * 2 > scanned:
        error = ("GitHub App can't read repository contents (HTTP 403 on "
                 f"{forbidden} of {scanned} repositories). Approve the `contents: read` permission "
                 "on the App's installation, then scan again.")
    return {"error": error, "failed": len(failures), "rate_limited": rate_limited,
            "failures": [{"repo": r, "reason": why} for r, _, why in failures[:MAX_FAILURES_SHOWN]]}


def fetch_pipelines(progress, client_factory=GithubClient) -> tuple:
    """(repos, source_info, repos_scanned, report) across every org in ALLOWED_ORGS. ``report`` holds the
    permission banner text, the failed-repo count and first reasons, and whether the rate limit stopped the scan."""
    repos, scanned, org_errors, failures, skipped = [], 0, [], [], 0
    guard, client = RateGuard(), None
    if not github_app_configured():
        return [], {}, 0, {"error": "GitHub App is not configured yet", "failed": 0, "failures": [], "rate_limited": False}
    for org in sorted(ALLOWED_ORGS):
        try:
            token = installation_token(org)
            names = list_installation_repos(org)
        except Exception as e:  # noqa: BLE001
            org_errors.append(f"{org}: {e}")
            failures.append((org, 0, f"{org}: could not list repositories ({e})"))
            continue
        client = client_factory(token, guard=guard)
        progress(total_add=len(names))

        def one(name, org=org, client=client):
            try:
                if guard.hit:
                    return None, (0, "skipped: rate limit reached"), True
                return scan_repo_pipelines(client, org, name), None, False
            except GithubError as err:
                if err.status == 409:  # GitHub answers 409 for a repo without any commit: nothing to scan
                    return {"repo": f"{org}/{name}", "workflows": [], "actions": []}, None, False
                # a spent rate limit is not a permission problem: status 0 keeps it out of the 403 count
                return None, (0 if err.rate_limited else err.status, str(err)), err.rate_limited
            except Exception as exc:  # noqa: BLE001
                return None, (0, f"{type(exc).__name__}: {exc}"), False
            finally:
                progress(done_add=1)
        with ThreadPoolExecutor(max_workers=MAX_SCAN_WORKERS) as pool:
            for name, (found, problem, _) in zip(names, pool.map(one, names), strict=True):
                scanned += 1
                if found:
                    repos.append(found)
                elif problem and problem[1].startswith("skipped"):
                    skipped += 1
                elif problem:
                    failures.append((f"{org}/{name}", problem[0], f"{org}/{name}: {problem[1]}"))
    if client is not None and not guard.hit:
        wanted = sorted({u["repo"] for r in repos for w in r["workflows"] for _, u in workflow_uses(w)
                         if u["kind"] in ("tag", "sha", "branch") and u["repo"]} |
                        {r["repo"] for r in repos if any(w["kind"] == "reusable" for w in r["workflows"]) or r["actions"]})[:MAX_SOURCES]
        with ThreadPoolExecutor(max_workers=MAX_SCAN_WORKERS) as pool:
            infos = list(pool.map(lambda s: fetch_source_info(s, client), wanted))
        source_info = dict(zip(wanted, infos, strict=True))
    else:
        source_info = {}
    report = summarize_failures(failures, scanned, guard.hit)
    report["skipped"] = skipped
    if org_errors:
        report["error"] = "; ".join(filter(None, [report["error"], *org_errors]))
    return repos, source_info, scanned, report


def _now_stamp() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _run_pipeline_scan():
    def progress(total_add=0, done_add=0):
        with _pipeline_scan_lock:
            _pipeline_scan["total"] += total_add
            _pipeline_scan["done"] += done_add
    try:
        repos, info, scanned, report = fetch_pipelines(progress)
        data = {**build_pipeline_data(repos, info), **report, "repos_scanned": scanned, "finished": _now_stamp()}
    except Exception as e:  # noqa: BLE001 - the thread must always finish
        print(f"pipeline scan failed: {e}", flush=True)
        data = {"repos": [], "central": {}, "external": {}, "error": f"scan failed: {e}", "repos_scanned": 0, "failed": 0,
                "failures": [], "rate_limited": False,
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
