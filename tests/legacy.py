"""The legacy single-file receiver, loaded as an oracle for golden tests.

The new app must render the same HTML for the same data. Load the legacy module here, stub its
data functions (``legacy.list_ciintegrations = lambda: [...]``) and the new ones the same way,
then compare with ``htmlcmp.same``.
"""

import importlib.util
from pathlib import Path

LEGACY_PATH = (
    Path(__file__).resolve().parents[1]
    / "charts" / "itl-forgejo" / "scripts" / "ci-integrations" / "webhook-receiver"
    / "github_webhook_receiver.py"
)

_module = None


def load():
    global _module
    if _module is None:
        spec = importlib.util.spec_from_file_location("legacy_receiver", LEGACY_PATH)
        _module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_module)
    return _module
