"""CIIntegration custom resources (ci.itl.io): list, get, patch, request deletion, create.

access goes through the Kubernetes client.
"""

import re
from datetime import UTC, datetime

from base.config.settings import (
    CR_NAMESPACE,
    DEFAULT_AUTH_STRATEGY,
    DEFAULT_CONFIGURE_GITHUB,
    DEFAULT_SCOPE,
    DEFAULT_TEAM_NAME,
)
from base.services import kube

# Strategies whose identity is matched by token claims, so one identity can cover several repos.
OIDC_STRATEGIES = ("github-oidc", "forgejo-oidc")


def repos_of_spec(spec: dict) -> list:
    """The repos a spec covers: repoNames, else the single repoName, else nothing (org-wide)."""
    names = spec.get("repoNames") or []
    return list(names) if names else ([spec["repoName"]] if spec.get("repoName") else [])


def spec_without_repo(spec: dict, repo: str) -> dict | None:
    """The spec update that drops ``repo`` from what this identity covers, or None when that is not
    allowed: the repo is not covered, or it is the last one (dropping it would turn the identity
    org-wide, which widens access instead of removing it)."""
    covered = repos_of_spec(spec)
    if repo not in covered or len(covered) < 2:
        return None
    return {"repoNames": sorted(r for r in covered if r != repo), "repoName": None}


def slugify(repo_name: str) -> str:
    # Deterministic, mechanical - NOT the human-chosen short names existing integrations use
    # (e.g. "itl-cli-ci" for repo "ITL.ControlPlane.CLI") - automation needs a fixed rule, not
    # judgment. "ITL.Website" -> "itl-website".
    return re.sub(r"[^a-z0-9]+", "-", repo_name.lower()).strip("-")


def _get_cr(namespace: str, name: str):
    return kube.get_kube().get_custom_object(kube.CI_GROUP, kube.CI_VERSION, kube.CI_PLURAL, namespace, name)


def _replace_cr(cr: dict) -> None:
    meta = cr["metadata"]
    kube.get_kube().replace_custom_object(
        kube.CI_GROUP, kube.CI_VERSION, kube.CI_PLURAL, meta.get("namespace", CR_NAMESPACE), meta["name"], cr)


def ciintegration_exists(name: str) -> bool:
    try:
        return _get_cr(CR_NAMESPACE, name) is not None
    except Exception:  # noqa: BLE001 - keeps the original behaviour: any failure reads as "not there"
        return False


def list_ciintegrations() -> list:
    """Every CIIntegration CR in CR_NAMESPACE - NOT cluster-wide (`-A`): confirmed live that
    this receiver's own ServiceAccount is bound to the `ci-integration-operator` ClusterRole
    via a (namespaced) RoleBinding, which only grants its verbs within that one namespace,
    never cluster-wide, regardless of what the ClusterRole itself declares - a `-A` request
    comes back `Forbidden: ... at the cluster scope` even though every CIIntegration CR this
    chart creates already lives in CR_NAMESPACE anyway (confirmed live: all 10 existing ones
    do), so narrowing the query is correct, not just a workaround - it also avoids needing a
    broader ClusterRoleBinding for a management-page nicety. This bug previously made
    /manage's CIIntegration table - and therefore the whole accounts page - silently render as
    empty every time, with no visible error (the kubectl failure here was caught and turned
    into a plain empty list). Reads only the fields this CRD's own schema actually exposes
    (confirmed live against the CRD and a real CR, not guessed):
    spec.{clientId,org,repoProvider,repoOrg,repoName,authStrategy,teamName,scope} and
    status.{phase,audience,lastReconcileTime,message}. Still returns an empty list on any
    kubectl failure rather than raising - this is a dashboard, not a critical path."""
    try:
        items = kube.get_kube().list_custom_objects(kube.CI_GROUP, kube.CI_VERSION, kube.CI_PLURAL, CR_NAMESPACE)
    except Exception:  # noqa: BLE001 - dashboard, see docstring
        return []
    out = []
    for item in items:
        spec = item.get("spec", {})
        status = item.get("status", {})
        out.append({
            "namespace": item.get("metadata", {}).get("namespace", ""),
            "name": item.get("metadata", {}).get("name", ""),
            "age": item.get("metadata", {}).get("creationTimestamp", ""),
            "clientId": spec.get("clientId", ""),
            "org": spec.get("org", ""),
            "repoProvider": spec.get("repoProvider", ""),
            "repoOrg": spec.get("repoOrg", ""),
            "repoName": spec.get("repoName", ""),
            "repoNames": spec.get("repoNames") or [],
            "deleteRequested": ((item.get("metadata") or {}).get("annotations") or {}).get(DELETE_ANNOTATION) == "true",
            "authStrategy": spec.get("authStrategy", ""),
            "teamName": spec.get("teamName", ""),
            "accessLevel": spec.get("accessLevel", "write"),
            "scope": spec.get("scope", ""),
            "phase": status.get("phase", ""),
            "audience": status.get("audience", ""),
            "lastReconcileTime": status.get("lastReconcileTime", ""),
            "message": status.get("message", ""),
        })
    return out


def get_ciintegration(namespace: str, name: str):
    """Full spec dict for one CR, or None - used by the account edit view/patch, which needs
    every current field (not just list_ciintegrations()'s flattened display subset) to safely
    merge an edit into the live spec without clobbering fields the form doesn't expose
    (signedJwt, etc)."""
    try:
        return _get_cr(namespace, name)
    except Exception:  # noqa: BLE001 - keeps the original behaviour: any failure reads as "not found"
        return None


def patch_ciintegration_spec(namespace: str, name: str, spec_updates: dict) -> None:
    """Read-modify-replace (GET + PUT), not a PATCH - the
    ci-integration-operator ClusterRole this ServiceAccount is already bound to (deployment.yaml's
    own top comment: reused deliberately, not narrowed) grants `update` on ciintegrations but
    not `patch` (confirmed live: get/list/watch/create/update only) - `replace` is an HTTP PUT,
    authorized by `update`, so this needs no new RBAC at all. This only ever reaches the
    reconciler's NEXT scheduled pass (ciIntegrationController.schedule is a CronJob, polling -
    confirmed live, not a watch-based controller) - it never grants access itself, exactly like
    provision_repo() applying a brand-new CR never does either.

    A value of None in spec_updates REMOVES that key from spec entirely, rather than setting
    it to JSON null - several spec fields (e.g. repoName) are typed `string` with no
    `nullable: true` in the CRD schema, so writing an actual null there would be rejected by
    the API server's own validation, not treated as "unset this field"."""
    cr = get_ciintegration(namespace, name)
    if cr is None:
        raise RuntimeError(f"CIIntegration {name!r} not found in namespace {namespace!r}")
    for key, value in spec_updates.items():
        if value is None:
            cr["spec"].pop(key, None)
        else:
            cr["spec"][key] = value
    # status is a separate subresource (confirmed in the CRD's own schema) - kubectl replace
    # on the main resource ignores whatever's in this submitted object's .status entirely, but
    # strip it anyway so there's no confusion reading this code later.
    cr.pop("status", None)
    _replace_cr(cr)


DELETE_ANNOTATION = "ci.itl.io/delete-requested"


def request_ci_deletion(namespace: str, name: str, who: str) -> None:
    """Marks a CR for deletion instead of deleting it: the reconciler (which holds the Forgejo
    admin and Keycloak credentials this receiver deliberately doesn't) revokes the bot's
    access first - team memberships, login, Keycloak client - and only then deletes the CR.
    Deleting the CR directly would show "deleted" while CI access kept working."""
    cr = get_ciintegration(namespace, name)
    if cr is None:
        raise RuntimeError(f"CIIntegration {name!r} not found in namespace {namespace!r}")
    annotations = cr.setdefault("metadata", {}).setdefault("annotations", {})
    annotations[DELETE_ANNOTATION] = "true"
    annotations["ci.itl.io/delete-requested-by"] = who
    annotations["ci.itl.io/delete-requested-at"] = datetime.now(UTC).isoformat(timespec="seconds")
    cr.pop("status", None)
    _replace_cr(cr)


def create_ciintegration(client_id: str, username: str, repo_org: str, repo_name: str) -> None:
    manifest = {
        "apiVersion": "ci.itl.io/v1alpha1",
        "kind": "CIIntegration",
        "metadata": {"name": client_id, "namespace": CR_NAMESPACE},
        "spec": {
            "clientId": client_id,
            "forgejoUsername": username,
            "org": repo_org,
            "teamName": DEFAULT_TEAM_NAME,
            "scope": DEFAULT_SCOPE,
            "repoProvider": "github",
            "repoOrg": repo_org,
            "repoName": repo_name,
            "authStrategy": DEFAULT_AUTH_STRATEGY,
        },
    }
    if DEFAULT_CONFIGURE_GITHUB:
        manifest["spec"]["configureGithub"] = True
    kube.get_kube().apply_custom_object(
        kube.CI_GROUP, kube.CI_VERSION, kube.CI_PLURAL, CR_NAMESPACE, client_id, manifest)
