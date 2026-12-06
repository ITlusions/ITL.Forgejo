"""Audit trail kept in a ConfigMap.

Behaviour matches the legacy receiver; reads and writes go through the Kubernetes client.
"""

import json
import os
import threading
from datetime import UTC, datetime

from base.config.settings import RELEASE_NAMESPACE
from base.services import kube

AUDIT_CONFIGMAP_NAME = os.environ.get("AUDIT_CONFIGMAP_NAME", "")


AUDIT_MAX_ENTRIES = 500

# The process lock only serialises threads of this pod; the resourceVersion check below also
# protects against a second replica or a rollout overlap writing the same ConfigMap.
AUDIT_WRITE_ATTEMPTS = 5


_audit_lock = threading.Lock()


def _entries_of(cm) -> list:
    raw = ((cm or {}).get("data") or {}).get("audit.json", "")
    try:
        entries = json.loads(raw) if raw.strip() else []
    except json.JSONDecodeError:
        return []
    return entries if isinstance(entries, list) else []


def read_audit() -> list:
    """Newest first."""
    if not AUDIT_CONFIGMAP_NAME:
        return []
    try:
        cm = kube.get_kube().get_configmap(RELEASE_NAMESPACE, AUDIT_CONFIGMAP_NAME)
    except Exception:  # noqa: BLE001 - legacy parity: an unreadable trail shows as empty
        return []
    return _entries_of(cm)


def append_audit(who: str, action: str, target: str) -> None:
    """Records one change made through the portal. Best-effort: a failed audit write is
    logged but never undoes or blocks the change itself. Capped at AUDIT_MAX_ENTRIES so the
    ConfigMap stays far below its 1 MiB limit. Each attempt re-reads the ConfigMap and writes
    back against the resourceVersion it read, so a concurrent writer causes a retry instead of
    a lost entry."""
    if not AUDIT_CONFIGMAP_NAME:
        return
    entry = {"at": datetime.now(UTC).isoformat(timespec="seconds"), "who": who or "system",
             "action": action, "target": target}
    with _audit_lock:
        try:
            k = kube.get_kube()
            for _ in range(AUDIT_WRITE_ATTEMPTS):
                cm = k.get_configmap(RELEASE_NAMESPACE, AUDIT_CONFIGMAP_NAME)
                data = {"audit.json": json.dumps(([entry] + _entries_of(cm))[:AUDIT_MAX_ENTRIES])}
                try:
                    if cm is None:
                        k.create_configmap(RELEASE_NAMESPACE, AUDIT_CONFIGMAP_NAME, data)
                    else:
                        version = (cm.get("metadata") or {}).get("resourceVersion")
                        k.apply_configmap(RELEASE_NAMESPACE, AUDIT_CONFIGMAP_NAME, data, resource_version=version)
                    return
                except kube.KubeConflict:
                    continue
            raise RuntimeError(f"gave up after {AUDIT_WRITE_ATTEMPTS} conflicting writes")
        except Exception as e:  # noqa: BLE001 - see docstring
            print(f"audit write failed ({action} {target}): {e}", flush=True)
