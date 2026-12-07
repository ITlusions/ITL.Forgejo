"""Forgejo's Actions runner admin API, read-only.

The portal's Forgejo token (``FORGEJO_PACKAGES_TOKEN_FILE``) is a package-registry token. The admin
runner endpoints need an administrator token with ``read:admin``, so every call here can fail with
401/403/404 and the caller must treat that as "no data", never as "no runners". Each function
returns ``(data, error)``; ``error`` is a short human sentence and never contains the token.
"""

import json
import urllib.error

from base.services import forgejo

PAGE_SIZE = 50
MAX_PAGES = 10
TIMEOUT_SECONDS = 8
ATTEMPTS = 2  # one retry: the cluster resolver drops the occasional lookup

_repo_names: dict[int, str] = {}


def _describe(exc: Exception) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        if exc.code in (401, 403):
            return ("the Forgejo token has no administrator scope (read:admin), so runner status is "
                    "taken from the Kubernetes pods only")
        if exc.code == 404:
            return "this Forgejo version does not expose the admin runner API"
        return f"Forgejo answered HTTP {exc.code}"
    return f"Forgejo is not reachable ({type(exc).__name__})"


def _get(path: str):
    headers, token = forgejo._auth_headers()
    if not token:
        raise PermissionError("no Forgejo API token is configured for the portal")
    last: Exception | None = None
    for _ in range(ATTEMPTS):
        try:
            return forgejo.get_json(f"{forgejo.FORGEJO_API_URL}{path}", headers, timeout=TIMEOUT_SECONDS)
        except urllib.error.HTTPError:
            raise  # an HTTP answer is final, retrying cannot change it
        except (urllib.error.URLError, OSError, json.JSONDecodeError) as e:
            last = e
    raise last  # type: ignore[misc]


def _list(path: str, key: str = "") -> list:
    items: list = []
    for page in range(1, MAX_PAGES + 1):
        sep = "&" if "?" in path else "?"
        batch = _get(f"{path}{sep}limit={PAGE_SIZE}&page={page}")
        if isinstance(batch, dict):
            batch = batch.get(key) or []
        items.extend(batch)
        if len(batch) < PAGE_SIZE:
            break
    return items


def _safe(fn):
    try:
        return fn(), ""
    except PermissionError as e:
        return None, str(e)
    except Exception as e:  # noqa: BLE001 - any failure means "no data" for this source
        return None, _describe(e)


def list_runners() -> tuple:
    """(runners, error): every registered runner as Forgejo reports it, or (None, why not)."""
    return _safe(lambda: _list("/api/v1/admin/actions/runners", "runners"))


def waiting_jobs() -> tuple:
    """(jobs, error): jobs queued for a runner. Forgejo gives no creation time, so none is shown."""
    def fetch():
        jobs = _list("/api/v1/admin/actions/runners/jobs", "jobs")
        return [j for j in jobs if (j.get("status") or "waiting") == "waiting"]
    return _safe(fetch)


def repo_label(repo_id) -> str:
    """owner/name for a repository id, cached; the plain id when the lookup fails."""
    if not isinstance(repo_id, int) or repo_id <= 0:
        return ""
    if repo_id not in _repo_names:
        try:
            _repo_names[repo_id] = str(_get(f"/api/v1/repositories/{repo_id}").get("full_name") or "")
        except Exception:  # noqa: BLE001 - cosmetic lookup
            return f"repository #{repo_id}"
    return _repo_names[repo_id] or f"repository #{repo_id}"
