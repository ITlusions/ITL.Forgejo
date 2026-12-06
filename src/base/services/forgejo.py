"""Forgejo package registry client: the published side of the package catalog.

Registry owners are a comma-separated list (``FORGEJO_PACKAGES_OWNERS``) so one portal can show
packages of several Forgejo organizations. ``FORGEJO_PACKAGES_OWNER`` (single value) and then
``OWNER_ORG`` remain as fallbacks, which keeps existing deployments working unchanged.
"""

import json
import os
import urllib.parse
import urllib.request

from base.config.settings import HOMEPAGE_URL, OWNER_ORG

FORGEJO_API_URL = os.environ.get("FORGEJO_API_URL", HOMEPAGE_URL).rstrip("/")
FORGEJO_PACKAGES_TOKEN_FILE = os.environ.get("FORGEJO_PACKAGES_TOKEN_FILE", "")
PACKAGE_TYPES = {"helm": "Helm charts", "container": "Container images", "pypi": "Python packages"}
PAGE_SIZE = 50


def package_owners() -> list:
    """Registry owners to scan, in configured order, without duplicates (case-insensitive).
    Read at call time so a changed environment (and tests) take effect without a re-import."""
    raw = os.environ.get("FORGEJO_PACKAGES_OWNERS") or os.environ.get("FORGEJO_PACKAGES_OWNER") or OWNER_ORG
    owners, seen = [], set()
    for owner in (part.strip() for part in raw.split(",")):
        if owner and owner.lower() not in seen:
            seen.add(owner.lower())
            owners.append(owner)
    return owners


def _forgejo_packages_token() -> str:
    try:
        return open(FORGEJO_PACKAGES_TOKEN_FILE).read().strip() if FORGEJO_PACKAGES_TOKEN_FILE else ""
    except OSError:
        return ""


def get_json(url: str, headers: dict, timeout: int = 15):
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read())


def _auth_headers() -> tuple:
    headers = {"Accept": "application/json"}
    token = _forgejo_packages_token()
    if token:
        headers["Authorization"] = f"token {token}"
    return headers, token


def fetch_published_packages() -> tuple:
    """(packages, error). Newest created_at per (owner, type, name) is 'latest'; every package
    carries the registry ``owner`` it was found under."""
    headers, token = _auth_headers()
    owners = package_owners()
    grouped, errors = {}, []
    for owner in owners:
        for ptype in PACKAGE_TYPES:
            page = 1
            try:
                while True:
                    batch = get_json(
                        f"{FORGEJO_API_URL}/api/v1/packages/{urllib.parse.quote(owner)}"
                        f"?type={ptype}&limit={PAGE_SIZE}&page={page}", headers)
                    for p in batch:
                        key = (owner.lower(), ptype, p["name"].lower())
                        g = grouped.setdefault(key, {"type": ptype, "name": p["name"], "versions": 0, "latest": "",
                                                     "updated": "", "repo": "", "owner": owner})
                        g["versions"] += 1
                        if p.get("created_at", "") >= g["updated"]:
                            g["latest"], g["updated"] = p.get("version", ""), p.get("created_at", "")
                        g["repo"] = g["repo"] or (p.get("repository") or {}).get("full_name", "")
                    if len(batch) < PAGE_SIZE:
                        break
                    page += 1
            except Exception as e:  # noqa: BLE001 - one type failing must not hide the others
                where = f"{owner}/{ptype}" if len(owners) > 1 else ptype
                errors.append(f"Forgejo packages ({where}): {e}"
                              + ("" if token else " - no token configured, only public packages are visible"))
    # One owner: the last failure wins, as before. Several owners: keep every failure visible.
    shown = errors[-1:] if len(owners) <= 1 else errors
    return list(grouped.values()), "; ".join(shown)


def fetch_package_files(ptype: str, name: str, version: str, owner: str = "") -> tuple:
    """(files, error): the uploaded files of one published package version."""
    headers, _token = _auth_headers()
    owner = owner or (package_owners() or [""])[0]
    try:
        files = get_json(f"{FORGEJO_API_URL}/api/v1/packages/{urllib.parse.quote(owner)}/{ptype}/"
                         f"{urllib.parse.quote(name, safe='')}/{urllib.parse.quote(version, safe='')}/files", headers)
        return files, ""
    except Exception as e:  # noqa: BLE001 - the detail page still renders without it
        return [], str(e)
