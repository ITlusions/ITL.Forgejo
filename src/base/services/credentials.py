"""Credentials the GitHub App /setup flow stores in a mounted Secret volume.

Ported verbatim from the legacy single-file receiver; the logic is unchanged.
"""

import os

from base.config.settings import CREDENTIALS_DIR


def read_credential(key: str):
    """None if the credentials Secret doesn't exist yet (pre-/setup) or lacks this key - never
    raises, since both /github-webhook and /github-app-callback need to distinguish "not
    configured yet" from a real error. Read fresh every call, not cached: a kubelet-projected
    Secret volume updates in place (~60-90s after the Secret itself changes) without a pod
    restart, so re-running /setup and getting a new Secret written takes effect without having
    to bounce this Deployment."""
    path = os.path.join(CREDENTIALS_DIR, key)
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        return None


def github_app_configured() -> bool:
    return read_credential("app_id") is not None
