"""Managers: who may use the portal, plus the add / sync-owners / remove actions."""

import json

from flask import Response, render_template

from base import portal
from base.config.settings import ALLOWED_ORGS
from base.layout import _modal
from base.portal import page, read_form, require_manager
from base.services import audit, github
from base.services import managers as manager_store
from base.services.managers import TEAM_MANAGER_PREFIX

ADD_MANAGER_FIELDS = """
<div class="segmented">
  <label><input type="radio" name="is_team" value="" checked> User</label>
  <label><input type="radio" name="is_team" value="1"> Team</label>
</div>
<label class="field"><span id="mgrHint">Search GitHub members, or type an email address</span>
  <div class="ac-wrap">
    <input type="text" name="identity" id="mgrInput" required autocomplete="off" style="width:100%;"
      placeholder="Start typing a name">
    <div class="ac-list" id="mgrList" hidden></div>
  </div></label>
<p class="muted small" id="mgrPicked" style="margin:8px 0 0;"></p>"""
ADD_MANAGER_FOOT = ('<button class="btn btn-ghost" type="button" data-close>Cancel</button>'
                    '<button class="btn" type="submit">Add manager</button>')


@page("managers", "Managers")
def render_managers(identity: str, query: dict) -> str:
    managers = manager_store.read_managers() or []
    return render_template(
        "managers.html", managers=managers, identity=identity, team_prefix=TEAM_MANAGER_PREFIX,
        orgs=", ".join(sorted(ALLOWED_ORGS)) or "no configured org",
        modal=_modal("addManager", "Add manager", ADD_MANAGER_FIELDS, ADD_MANAGER_FOOT, action="/manage/managers/add"),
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
    # Case-insensitive: person entries are stored lowercased, but team entries keep the
    # org/team case they were added with (team:ITlusions/platform).
    remaining = [m for m in managers if m.lower() != identity.lower()]
    if len(remaining) == len(managers):
        return portal.show("managers", flash=f"{identity!r} is not a manager - nothing done.")
    manager_store.write_managers(remaining)
    audit.append_audit(actor, "Removed manager", identity)
    return portal.show("managers", flash=f"removed {identity!r} as a manager.")
