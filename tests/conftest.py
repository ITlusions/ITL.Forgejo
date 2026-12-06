"""Test environment: the same settings the legacy receiver tests use, set before `base` is imported."""

import os
import sys
from pathlib import Path

os.environ.update(
    CR_NAMESPACE="forgejo", RELEASE_NAMESPACE="forgejo", ALLOWED_ORGS="ITlusions",
    CREDENTIALS_SECRET_NAME="creds", CREDENTIALS_DIR="/nonexistent", MANIFEST_NAME="itl-ci-onboarding",
    HOMEPAGE_URL="https://git.itlusions.com", OWNER_ORG="ITlusions",
    PUBLIC_BASE_URL="https://control.git.itlusions.com", MANAGERS_CONFIGMAP_NAME="mgrs",
    AUDIT_CONFIGMAP_NAME="audit",
)
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
