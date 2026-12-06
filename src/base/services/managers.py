"""Who may use /manage: the managers ConfigMap.

Behaviour matches the legacy receiver; reads and writes go through the Kubernetes client.
"""

import json

from base.config.settings import MANAGERS_CONFIGMAP_NAME, RELEASE_NAMESPACE
from base.services import kube
from base.services.github import list_team_members


def read_managers():
    """None if the ConfigMap doesn't exist at all yet (bootstrap case - nobody's been granted
    access, so the next authenticated visitor becomes the first manager) - distinct from an
    empty list, which `_require_manager` also treats as needing a bootstrap rather than a
    permanent lockout. Read straight from the API (not a mounted volume, unlike
    read_credential) since this is checked on every single /setup and /manage request - no
    propagation lag to account for, and the data is small enough that polling the API per
    request is fine."""
    # Any API failure reads as "no ConfigMap", matching the legacy kubectl call with check=False.
    try:
        cm = kube.get_kube().get_configmap(RELEASE_NAMESPACE, MANAGERS_CONFIGMAP_NAME)
    except Exception:  # noqa: BLE001 - legacy parity, see docstring
        return None
    out = ((cm or {}).get("data") or {}).get("managers.json", "")
    if not out.strip():
        return None
    try:
        managers = json.loads(out)
        return managers if isinstance(managers, list) else None
    except json.JSONDecodeError:
        return None


def write_managers(managers: list) -> None:
    data = {"managers.json": json.dumps(sorted({m.strip() for m in managers if m.strip()}))}
    kube.get_kube().apply_configmap(RELEASE_NAMESPACE, MANAGERS_CONFIGMAP_NAME, data)


TEAM_MANAGER_PREFIX = "team:"  # a managers.json entry like "team:ITlusions/platform" means


def manager_entry_matches(entry: str, candidates: set) -> bool:
    if entry.startswith(TEAM_MANAGER_PREFIX):
        org_slug = entry[len(TEAM_MANAGER_PREFIX):]
        if "/" not in org_slug:
            return False
        org, slug = org_slug.split("/", 1)
        members = {m.lower() for m in list_team_members(org, slug)}
        return bool(candidates & members)
    return entry.lower() in candidates
