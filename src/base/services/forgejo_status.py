"""Forgejo status: read-only connection checks made with the portal's existing Forgejo service token.

The token is the one ``services/forgejo.py`` already uses for the package registry
(``FORGEJO_PACKAGES_TOKEN_FILE``). It is only ever placed in a request header: never returned, never put in an
error text. Each check yields ``{"key", "state", "title", "detail"}`` where state is ok | bad | warn | none:
``none`` means "could not be determined", which is different from a failure.

What can and cannot be known (see docs/1-ci-integrations/1.9-signed-jwt-auth.md, "forgejo-oidc"):

* Reachable and token valid: asked directly (``/api/v1/version``, ``/api/v1/user``).
* Actions: Forgejo exposes no instance-level switch over the API. The only observable is a repository's
  ``has_actions`` unit flag, so that is sampled and reported as such.
* OIDC ID tokens for Actions: ``ACTIONS_ID_TOKEN_REQUEST_URL`` / ``_TOKEN`` exist only inside a running job, so
  they cannot be tested from here. The repo docs record that they were empty on this instance.
"""

import threading
import time
import urllib.error
import urllib.parse
from datetime import UTC, datetime

from base.services import ciintegrations, forgejo

TIMEOUT_SECONDS = 6
SAMPLE_REPOS = 30

_lock = threading.Lock()
_last: dict = {}


def host() -> str:
    return urllib.parse.urlparse(forgejo.FORGEJO_API_URL).netloc or forgejo.FORGEJO_API_URL


def _call(path: str, headers: dict):
    """(data, error). One retry for network errors (DNS is fragile); an HTTP answer is final."""
    url = f"{forgejo.FORGEJO_API_URL}/api/v1{path}"
    error = ""
    for attempt in range(2):
        try:
            return forgejo.get_json(url, headers, timeout=TIMEOUT_SECONDS), ""
        except urllib.error.HTTPError as e:
            return None, f"HTTP {e.code}"
        except Exception as e:  # noqa: BLE001 - reported, never raised
            error = f"{type(e).__name__}"
            if isinstance(e, urllib.error.URLError):
                error += f": {e.reason}"
            time.sleep(0.2 * (attempt + 1))
    return None, error[:160]


def _check(key, state, title, detail):
    return {"key": key, "state": state, "title": title, "detail": detail}


def _reachable():
    data, err = _call("/version", {"Accept": "application/json"})
    if err:
        return _check("reachable", "bad", "Instance reachable", f"{forgejo.FORGEJO_API_URL}/api/v1/version failed: {err}"), False
    version = data.get("version", "") if isinstance(data, dict) else ""
    return _check("reachable", "ok", "Instance reachable", f"Forgejo {version}".strip() if version else "answered /api/v1/version"), True


def _token(headers, token_present):
    if not token_present:
        return _check("token", "none", "API token valid",
                      "No service token is configured (FORGEJO_PACKAGES_TOKEN_FILE is empty or unreadable), so only public data can be read.")
    data, err = _call("/user", headers)
    if err == "HTTP 401":
        return _check("token", "bad", "API token valid", "Forgejo rejected the token (HTTP 401): it is expired, revoked or wrong.")
    if err:
        return _check("token", "bad", "API token valid", f"Could not verify the token: {err}")
    login = data.get("login", "") if isinstance(data, dict) else ""
    return _check("token", "ok", "API token valid", f"service account {login}" if login else "token accepted")


def _actions(headers, reachable):
    if not reachable:
        return _check("actions", "none", "Actions enabled", "Not checked: the instance was not reachable.")
    note = " Forgejo has no API for the instance-level [actions] ENABLED setting; this is what the repositories report."
    repos, errors = [], []
    for owner in forgejo.package_owners():
        data, err = _call(f"/orgs/{urllib.parse.quote(owner)}/repos?limit={SAMPLE_REPOS}", headers)
        if err:
            errors.append(f"{owner}: {err}")
        elif isinstance(data, list):
            repos += data
    if not repos:
        why = "; ".join(errors) if errors else "no repositories visible to the token"
        return _check("actions", "none", "Actions enabled", f"Could not be determined ({why})." + note)
    enabled = sum(1 for r in repos if r.get("has_actions"))
    if enabled:
        return _check("actions", "ok", "Actions enabled", f"The Actions unit is on for {enabled} of {len(repos)} sampled repositories." + note)
    return _check("actions", "warn", "Actions enabled",
                  f"None of {len(repos)} sampled repositories has the Actions unit enabled: Actions may be off for the instance or just for these repositories." + note)


def _oidc():
    users = sorted(c["name"] for c in ciintegrations.list_ciintegrations() if c.get("authStrategy") == "forgejo-oidc")
    used = f" {len(users)} integration(s) use forgejo-oidc: {', '.join(users)}." if users else " No integration uses forgejo-oidc."
    return _check(
        "oidc", "warn", "OIDC ID tokens for Actions",
        "Cannot be tested from the portal: the token variables (ACTIONS_ID_TOKEN_REQUEST_URL and _TOKEN) exist only "
        "inside a running job. The repository docs record that on this instance they were empty even with "
        "id-token: write, so forgejo-oidc is currently blocked (no fix confirmed). "
        "To verify, print the URL from a job (a non-empty value means it works)." + used)


def run_checks() -> dict:
    """Run every check now and remember the result. Read-only."""
    headers, token = forgejo._auth_headers()
    reachable_check, reachable = _reachable()
    checks = [reachable_check, _token(headers, bool(token)) if reachable else
              _check("token", "none", "API token valid", "Not checked: the instance was not reachable."),
              _actions(headers, reachable), _oidc()]
    result = {"checks": checks, "at": datetime.now(UTC).isoformat(timespec="seconds"), "host": host()}
    with _lock:
        _last.clear()
        _last.update(result)
    return result


def last_result() -> dict | None:
    with _lock:
        return dict(_last) if _last else None
