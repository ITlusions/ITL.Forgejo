"""Repositories an App installation can see, with the flags the Re-provision page needs (archived).

``github.list_installation_repos`` returns names only. The page must tell "archived, skipped" apart, so this
module reads the same ``/installation/repositories`` endpoint but keeps each repo's ``archived`` flag. It
keeps one connection open for all pages of an org and retries a failed request once, since every lookup is a
DNS query and the cluster resolver is not always reliable. Returns None (never raises) when GitHub cannot be read.
"""

import http.client
import json
import time

from base.services import github

API_HOST = "api.github.com"
PAGE_SIZE = 100
TIMEOUT_SECONDS = 10
ATTEMPTS = 2
RETRY_DELAY_SECONDS = 0.5


def _get_json(conn: http.client.HTTPSConnection, path: str, token: str) -> dict:
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
               "User-Agent": "itl-ci-portal"}
    last: Exception | None = None
    for attempt in range(ATTEMPTS):
        try:
            conn.request("GET", path, headers=headers)
            response = conn.getresponse()
            body = response.read()
            if response.status != 200:
                raise RuntimeError(f"HTTP {response.status}")
            return json.loads(body)
        except Exception as e:  # noqa: BLE001 - retried once, then reported to the caller
            last = e
            conn.close()  # the next request reconnects
            if attempt + 1 < ATTEMPTS:
                time.sleep(RETRY_DELAY_SECONDS)
    raise last or RuntimeError("request failed")


def list_org_repos(org: str):
    """``[{"name", "archived"}]`` sorted by name for the repos the App's installation on ``org`` can see,
    or None when the lookup failed."""
    conn = None
    try:
        token = github.installation_token(org)
        conn = http.client.HTTPSConnection(API_HOST, timeout=TIMEOUT_SECONDS)
        repos, page, total = [], 1, None
        while total is None or len(repos) < total:
            data = _get_json(conn, f"/installation/repositories?per_page={PAGE_SIZE}&page={page}", token)
            total = data.get("total_count", 0)
            batch = data.get("repositories", [])
            if not batch:
                break
            repos.extend({"name": r["name"], "archived": bool(r.get("archived"))} for r in batch)
            page += 1
        return sorted(repos, key=lambda r: r["name"])
    except Exception as e:  # noqa: BLE001 - the page falls back to the plain name list
        print(f"reprovision.list_org_repos({org!r}) failed: {e}", flush=True)
        return None
    finally:
        if conn is not None:
            conn.close()
