"""Managers (Access control): who may use the portal, plus the add / sync-owners / remove actions."""

import json
import threading
import time

from flask import Response, render_template

from base import portal
from base.config.settings import ALLOWED_ORGS
from base.portal import current_identity_candidates, page, read_form, require_manager
from base.services import audit, github
from base.services import managers as manager_store
from base.services.managers import TEAM_MANAGER_PREFIX

OWNER_CACHE_SECONDS = 60
_owner_lock = threading.Lock()
_owner_cache: dict = {"at": 0.0, "orgs": None, "owners": set()}


def org_owner_logins() -> set:
    """Lowercased GitHub logins that are an Owner of one of the allowed orgs right now. The managers list
    stores no provenance (an entry added by hand and one added by "Sync GitHub org owners" look the same),
    so the "GitHub owner" type is derived live from GitHub, and cached for a minute because it costs one
    call per org. When GitHub cannot be read the set is empty and the entry simply shows as a User."""
    orgs = frozenset(ALLOWED_ORGS)
    if not orgs:
        return set()
    with _owner_lock:
        if _owner_cache["orgs"] == orgs and time.monotonic() - _owner_cache["at"] < OWNER_CACHE_SECONDS:
            return set(_owner_cache["owners"])
        owners = set()
        for org in sorted(orgs):
            owners.update(login.lower() for login in github.list_org_owners(org))
        _owner_cache.update({"at": time.monotonic(), "orgs": orgs, "owners": owners})
        return set(owners)


def forget_org_owners() -> None:
    with _owner_lock:
        _owner_cache.update({"at": 0.0, "orgs": None, "owners": set()})


def role_assignments(managers: list, identity: str, candidates: set) -> list:
    """One row per manager entry: Name, Type (User, Team, GitHub owner), Role and Scope are fixed
    ("Manager", "This portal": the list grants nothing else). Your own row has no Remove."""
    owners = org_owner_logins() if any("@" not in m and not m.startswith(TEAM_MANAGER_PREFIX) for m in managers) else set()
    rows = []
    for entry in managers:
        is_team = entry.startswith(TEAM_MANAGER_PREFIX)
        if is_team:
            kind = "Team"
        elif entry.lower() in owners:
            kind = "GitHub owner"
        else:
            kind = "User"
        you = entry == identity or (not is_team and entry.lower() in candidates)
        rows.append({
            "entry": entry, "name": entry[len(TEAM_MANAGER_PREFIX):] if is_team else entry, "type": kind,
            "team": is_team, "you": you, "role": "Manager", "scope": "This portal",
        })
    return rows


@page("managers", "Access control (IAM)")
def render_managers(identity: str, query: dict) -> str:
    managers = manager_store.read_managers() or []
    return render_template(
        "managers.html", managers=managers, rows=role_assignments(managers, identity, current_identity_candidates()),
        orgs=", ".join(sorted(ALLOWED_ORGS)) or "no configured org",
        managers_json=json.dumps([m.lower() for m in managers]),
    )


def manager_add():
    identity = require_manager()
    if isinstance(identity, Response):
        return identity
    params = read_form()
    raw = params.get("identity", "").strip()
    is_team = params.get("is_team") == "1"
    if not raw:
        return portal.show("managers", flash="identity is required - nothing done.")
    if is_team:
        if "/" not in raw:
            return portal.show("managers", flash=f"{raw!r} doesn't look like org/team-slug - nothing done.")
        entry = TEAM_MANAGER_PREFIX + raw
    else:
        entry = raw.lower()
    managers = manager_store.read_managers() or []
    if entry in managers:
        return portal.show("managers", flash=f"{raw!r} is already a manager - nothing done.")
    manager_store.write_managers([*managers, entry])
    audit.append_audit(identity, "Added manager", entry)
    return portal.show("managers", flash=f"added {'team ' if is_team else ''}{raw!r} as a manager.")


def manager_sync_owners():
    identity = require_manager()
    if isinstance(identity, Response):
        return identity
    managers = set(manager_store.read_managers() or [])
    before = len(managers)
    for org in sorted(ALLOWED_ORGS):
        managers.update(login.lower() for login in github.list_org_owners(org))
    manager_store.write_managers(sorted(managers))
    forget_org_owners()
    added = len(managers) - before
    audit.append_audit(identity, "Synced org owners", f"{added} manager(s) added")
    return portal.show("managers", flash=(
        f"added {added} org owner(s) as managers." if added
        else "no new org owners found - either everyone's already a manager, or the App's "
             "members:read permission hasn't been approved yet (see /setup)."
    ))


def manager_remove():
    actor = require_manager()
    if isinstance(actor, Response):
        return actor
    identity = read_form().get("identity", "").strip()
    managers = manager_store.read_managers() or []
    if len(managers) <= 1:
        return portal.show("managers", flash="at least one manager must remain - nothing done.")
    # The page offers no Remove on your own row; refuse it here too, so a hand-made request cannot
    # lock the caller out of the portal.
    if identity.lower() in current_identity_candidates() | {actor.lower()}:
        return portal.show("managers", flash="you can't remove yourself - ask another manager. Nothing done.")
    # Case-insensitive: person entries are stored lowercased, but team entries keep the
    # org/team case they were added with (team:ITlusions/platform).
    remaining = [m for m in managers if m.lower() != identity.lower()]
    if len(remaining) == len(managers):
        return portal.show("managers", flash=f"{identity!r} is not a manager - nothing done.")
    manager_store.write_managers(remaining)
    audit.append_audit(actor, "Removed manager", identity)
    return portal.show("managers", flash=f"removed {identity!r} as a manager.")
