"""Runtime configuration, read from the environment once at import.

The chart's Deployment sets these (charts/itl-forgejo/templates/ci-portal/deployment.yaml).
Required settings default to an empty string here so modules can be imported in tests;
``validate()`` is called at startup and fails fast when one is missing.
"""

import os

PORT = int(os.environ.get("PORT", "8080"))
CR_NAMESPACE = os.environ.get("CR_NAMESPACE", "")
RELEASE_NAMESPACE = os.environ.get("RELEASE_NAMESPACE", "")
ALLOWED_ORGS = set(os.environ.get("ALLOWED_ORGS", "").split(",")) - {""}
DEFAULT_AUTH_STRATEGY = os.environ.get("DEFAULT_AUTH_STRATEGY", "github-oidc")
# Issuers an external-oidc binding may trust (comma separated, exact match after one trailing "/" is stripped).
# Empty means the feature is unusable: fail closed. The reconciler reads the same variable.
EXTERNAL_OIDC_ALLOWED_ISSUERS = tuple(i.strip() for i in os.environ.get("EXTERNAL_OIDC_ALLOWED_ISSUERS", "").split(",") if i.strip())
DEFAULT_TEAM_NAME = os.environ.get("DEFAULT_TEAM_NAME", "ci-publishers")
DEFAULT_SCOPE = os.environ.get("DEFAULT_SCOPE", "write:package")
# New integrations get spec.configureGithub: the reconciler then writes the Forgejo audience back
# to the repo as GitHub Actions variables. Only on when the reconciler has a GitHub token.
DEFAULT_CONFIGURE_GITHUB = os.environ.get("DEFAULT_CONFIGURE_GITHUB", "false").lower() == "true"
# The reconciler's audience handling, read from the same chart values so the Configuration page can show it.
AUTO_ROTATE_AUDIENCE = os.environ.get("AUTO_ROTATE_AUDIENCE", "true").lower() == "true"
AUDIENCE_GRACE_HOURS = os.environ.get("AUDIENCE_GRACE_HOURS", "168")
GITHUB_ACCESS = os.environ.get("GITHUB_ACCESS", "none")  # app, token or none: how the reconciler writes variables
SKIP_FORKS = os.environ.get("SKIP_FORKS", "true").lower() == "true"
SKIP_ARCHIVED = os.environ.get("SKIP_ARCHIVED", "true").lower() == "true"

CREDENTIALS_SECRET_NAME = os.environ.get("CREDENTIALS_SECRET_NAME", "")
CREDENTIALS_DIR = os.environ.get("CREDENTIALS_DIR", "")  # mounted Secret volume
MANIFEST_NAME = os.environ.get("MANIFEST_NAME", "")
HOMEPAGE_URL = os.environ.get("HOMEPAGE_URL", "")
OWNER_ORG = os.environ.get("OWNER_ORG", "")  # which org's settings page creates the App
ICON_URL = "https://itlusions.nl/assets/img/favicon.png"
PUBLIC_BASE_URL = os.environ.get("PUBLIC_BASE_URL", "")  # this portal's own https:// Ingress host
MANAGERS_CONFIGMAP_NAME = os.environ.get("MANAGERS_CONFIGMAP_NAME", "")

_REQUIRED = (
    "CR_NAMESPACE", "RELEASE_NAMESPACE", "CREDENTIALS_SECRET_NAME", "CREDENTIALS_DIR",
    "MANIFEST_NAME", "HOMEPAGE_URL", "OWNER_ORG", "PUBLIC_BASE_URL", "MANAGERS_CONFIGMAP_NAME",
)


def validate() -> None:
    missing = [name for name in _REQUIRED if not os.environ.get(name)]
    if missing:
        raise RuntimeError(f"missing required environment variables: {', '.join(missing)}")
