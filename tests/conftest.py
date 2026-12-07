"""Test environment: the settings the app reads, set before `base` is imported."""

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
# Tests never talk to a real cluster. Without this a developer's kubeconfig leaks real counts (integrations, runners,
# bindings) into the page digests, and CI, which has no cluster, then renders different pages than the stored ones.
os.environ["KUBECONFIG"] = str(Path(__file__).resolve().parent / "no-such-kubeconfig")
for _cluster_var in ("KUBERNETES_SERVICE_HOST", "KUBERNETES_SERVICE_PORT"):
    os.environ.pop(_cluster_var, None)
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
