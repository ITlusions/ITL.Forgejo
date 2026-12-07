"""Repos of an org as the GitHub App sees them, with the archived flag.

Feeds the "Add a repo" dropdown of an integration and the Re-provision flyout. github.list_installation_repos
returns names only; here the archived/fork flags are kept too. A GitHub lookup is a DNS query plus two HTTPS
calls on a fragile cluster resolver, so a result is cached for a minute and a transient failure is retried.
"""

import json
import threading
import time
import urllib.error
import urllib.request

from base.services import github

TTL_SECONDS = 60.0
FAILURE_TTL_SECONDS = 10.0
ATTEMPTS = 3
RETRY_PAUSE_SECONDS = 0.4
PAGE_SIZE = 100
MAX_PAGES = 20

_lock = threading.Lock()
_cache: dict[str, tuple[float, list | None]] = {}


def clear_cache() -> None:
    with _lock:
        _cache.clear()


def _get_json(url: str, token: str) -> dict:
    last: Exception | None = None
    for attempt in range(ATTEMPTS):
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return json.loads(resp.read())
        except urllib.error.HTTPError as e:
            if e.code < 500:  # a client error will not change on retry
                raise
            last = e
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            last = e
        time.sleep(RETRY_PAUSE_SECONDS * (attempt + 1))
    raise last or RuntimeError("GitHub lookup failed")


def _fetch(org: str) -> list:
    token = github.installation_token(org)
    repos, page, total = [], 1, None
    while (total is None or len(repos) < total) and page <= MAX_PAGES:
        data = _get_json(f"https://api.github.com/installation/repositories?per_page={PAGE_SIZE}&page={page}", token)
        total = data.get("total_count", 0)
        batch = data.get("repositories", [])
        if not batch:
            break
        repos.extend({"name": r["name"], "archived": bool(r.get("archived")), "fork": bool(r.get("fork"))} for r in batch)
        page += 1
    return sorted(repos, key=lambda r: r["name"].lower())


def list_org_repos(org: str) -> list | None:
    """``[{"name", "archived", "fork"}]`` sorted by name, or None when GitHub could not be read (App not
    configured, not installed on ``org``, unreachable). An empty list means the installation sees no repos."""
    now = time.monotonic()
    with _lock:
        hit = _cache.get(org)
        if hit and now - hit[0] < (TTL_SECONDS if hit[1] is not None else FAILURE_TTL_SECONDS):
            return hit[1]
    try:
        repos = _fetch(org)
    except Exception as e:  # noqa: BLE001 - best effort, callers show an honest "could not read" state
        print(f"list_org_repos({org!r}) failed: {e}", flush=True)
        repos = None
    with _lock:
        _cache[org] = (time.monotonic(), repos)
    return repos
