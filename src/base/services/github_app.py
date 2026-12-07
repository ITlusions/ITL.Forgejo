"""GitHub App: data access for the GitHub App page and the shared problems source.

Everything here is read-only and best-effort: GitHub is asked with the App JWT (``GET /app`` and
``GET /orgs/{org}/installation``), answers are cached for ``TTL_SECONDS`` so a page load costs a handful
of calls at most, and a failure becomes an error string instead of an exception. ``refresh()`` drops the
caches (the page's Refresh button and "Run all checks").

Permissions are compared on three levels, never guessed:

* ``expected``   what the portal needs: ``github.github_app_manifest()["default_permissions"]``
* ``requested``  what the App is configured to request on GitHub (``GET /app`` -> ``permissions``)
* ``granted``    what one org's installation actually has (``GET /orgs/{org}/installation``)

Secrets never pass through here: the App object is rebuilt from a whitelist of public fields.
"""

import threading
import time
import urllib.error

from base.config.settings import ALLOWED_ORGS, OWNER_ORG, PUBLIC_BASE_URL
from base.services import github
from base.services.credentials import github_app_configured, read_credential

TTL_SECONDS = 60.0
LEVELS = {"read": 1, "write": 2, "admin": 3}
WEBHOOK_PATH = "/github-webhook"

_lock = threading.RLock()
_cache: dict = {}


def refresh() -> None:
    """Forget every cached answer so the next call asks GitHub again."""
    with _lock:
        _cache.clear()


def _cached(key, loader):
    now = time.monotonic()
    with _lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < TTL_SECONDS:
            return hit[1]
    value = loader()
    with _lock:
        _cache[key] = (time.monotonic(), value)
    return value


def _get(path: str):
    """GET with the App JWT. One retry: every lookup is a DNS query and the cluster resolver is fragile."""
    last = None
    for attempt in range(2):
        try:
            return github._github_app_request("GET", path)
        except urllib.error.HTTPError:
            raise  # an answer from GitHub: retrying changes nothing
        except Exception as e:  # noqa: BLE001 - network/DNS/JWT trouble, retried once
            last = e
            time.sleep(0.2 * (attempt + 1))
    raise last


def _error_text(e: Exception) -> str:
    if isinstance(e, urllib.error.HTTPError):
        return f"GitHub answered HTTP {e.code}"
    return f"{type(e).__name__}: {e}"[:200]


def expected_permissions() -> dict:
    """What the portal itself uses (the manifest it asks GitHub for)."""
    return dict(github.github_app_manifest()["default_permissions"])


def expected_events() -> list:
    return list(github.github_app_manifest()["default_events"])


def app_object() -> tuple:
    """(app, error): the App as GitHub reports it, reduced to public fields. ``app`` is None on failure."""
    if not github_app_configured():
        return None, "GitHub App is not configured"

    def load():
        try:
            raw = _get("/app") or {}
        except Exception as e:  # noqa: BLE001 - the page still renders without it
            return None, _error_text(e)
        owner = raw.get("owner") or {}
        return {
            "id": raw.get("id"), "slug": raw.get("slug", ""), "name": raw.get("name", ""),
            "owner": owner.get("login", ""), "html_url": raw.get("html_url", ""),
            "permissions": dict(raw.get("permissions") or {}), "events": list(raw.get("events") or []),
            "created_at": raw.get("created_at", ""), "updated_at": raw.get("updated_at", ""),
        }, ""

    return _cached("app", load)


def installation(org: str) -> dict:
    """One org's installation: ``state`` is True / False / None (unknown), plus id, permissions, repository
    selection and the settings page URL when installed."""
    if not github_app_configured():
        return {"org": org, "state": None, "error": "GitHub App is not configured"}

    def load():
        try:
            raw = _get(f"/orgs/{org}/installation") or {}
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return {"org": org, "state": False, "error": ""}
            return {"org": org, "state": None, "error": _error_text(e)}
        except Exception as e:  # noqa: BLE001
            return {"org": org, "state": None, "error": _error_text(e)}
        url = raw.get("html_url", "")
        return {
            "org": org, "state": True, "error": "", "id": raw.get("id"),
            "permissions": dict(raw.get("permissions") or {}), "events": list(raw.get("events") or []),
            "repository_selection": raw.get("repository_selection", ""),
            "settings_url": url if isinstance(url, str) and url.startswith("https://github.com/") else "",
        }

    return _cached(("install", org), load)


def org_ids(orgs) -> dict:
    """org login -> numeric id (cached: it never changes), for the per-org install consent link."""
    orgs = list(orgs)
    missing = [o for o in orgs if ("id", o) not in _cache]
    if missing:
        fetched = github.resolve_org_ids(missing)
        with _lock:
            for org in missing:
                if fetched.get(org) is not None:  # a failed lookup is retried next time, not remembered
                    _cache[("id", org)] = (float("inf"), fetched[org])
    with _lock:
        return {o: _cache[("id", o)][1] for o in orgs if ("id", o) in _cache}


def install_href(org: str) -> str:
    return github.install_url_for_org(org, org_ids([org]))


def _fmt(perms: dict) -> str:
    return ", ".join(f"{k}: {v}" for k, v in sorted(perms.items()))


def format_permissions(perms: dict) -> str:
    return _fmt(perms)


def missing_permissions(requested: dict, granted: dict) -> dict:
    """Permissions the App requests that the installation does not have at that level: name -> requested level."""
    return {name: level for name, level in requested.items()
            if LEVELS.get(granted.get(name, ""), 0) < LEVELS.get(level, 1)}


def beyond_permissions(actual: dict, expected: dict) -> dict:
    """Permissions above what the portal uses: name -> level, for anything absent from ``expected`` or held at
    a higher level than expected."""
    return {name: level for name, level in actual.items()
            if LEVELS.get(level, 1) > LEVELS.get(expected.get(name, ""), 0)}


def permission_report(orgs=None) -> dict:
    """Everything the permissions panel shows, from real reads only. Keys: ``app`` (or None), ``error``,
    ``expected``, ``requested`` (None when unreadable), ``orgs`` (one entry per org with ``missing`` and
    ``beyond``), ``beyond`` (union across the App request and every installation)."""
    orgs = sorted(ALLOWED_ORGS) if orgs is None else list(orgs)
    expected = expected_permissions()
    app, error = app_object()
    requested = app["permissions"] if app else None
    per_org, beyond = [], {}
    if requested is not None:
        beyond.update(beyond_permissions(requested, expected))
    for org in orgs:
        inst = installation(org)
        entry = {"org": org, "state": inst["state"], "error": inst.get("error", ""), "missing": {}, "beyond": {},
                 "granted": inst.get("permissions"), "settings_url": inst.get("settings_url", "")}
        if inst["state"] and requested is not None:
            entry["missing"] = missing_permissions(requested, inst["permissions"])
        if inst["state"]:
            entry["beyond"] = beyond_permissions(inst["permissions"], expected)
            for name, level in entry["beyond"].items():
                if LEVELS.get(level, 1) > LEVELS.get(beyond.get(name, ""), 0):
                    beyond[name] = level
        per_org.append(entry)
    return {"app": app, "error": error, "expected": expected, "requested": requested, "orgs": per_org,
            "beyond": beyond}


def app_json(report: dict | None = None, orgs=None) -> dict:
    """The App object for the JSON dialog. Whitelisted fields only: no client secret, webhook secret or key."""
    report = report or permission_report(orgs)
    app = report["app"] or {}
    return {
        "slug": app.get("slug") or (read_credential("slug") or "").strip(),
        "name": app.get("name", ""),
        "id": app.get("id") if app.get("id") is not None else _int_or_text((read_credential("app_id") or "").strip()),
        "owner": app.get("owner") or OWNER_ORG,
        "webhook": f"{PUBLIC_BASE_URL}{WEBHOOK_PATH}",
        "events": app.get("events") or expected_events(),
        "permissions": report["requested"] if report["requested"] is not None else None,
        "configured": github_app_configured(),
        "orgs": [{"name": o["org"], "installed": o["state"], "permissions": o["granted"]} for o in report["orgs"]],
    }


def _int_or_text(value: str):
    return int(value) if value.isdigit() else value
