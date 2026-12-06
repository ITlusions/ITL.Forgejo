"""Receives GitHub's `repository` webhook (via a GitHub App installation, one App installed
across every onboarded org) and auto-provisions a default, single-repo CIIntegration CR
(authStrategy: github-oidc) on `action: created` - see README.md. Applying the CR is all this
does; the existing crd-path reconciler (already running on its own schedule) picks it up from
there and provisions both the write and the companion read Authorized Integration, exactly as
it would for a manually-created CR.

Also serves the one-time App-creation bootstrap (GET /setup, GET /github-app-callback) - see
README.md's "Setting this up" section for the full manifest-flow walkthrough this automates.
Everything except the one human click on GitHub's own confirmation page is automatic: this
process writes the App's id/private key/webhook secret into a Kubernetes Secret itself, no
copy-pasting credentials by hand.
"""

import base64
import calendar
import csv
import hashlib
import hmac
import html
import io
import json
import os
import re
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("PORT", "8080"))
CR_NAMESPACE = os.environ["CR_NAMESPACE"]
RELEASE_NAMESPACE = os.environ["RELEASE_NAMESPACE"]
ALLOWED_ORGS = set(os.environ.get("ALLOWED_ORGS", "").split(",")) - {""}
DEFAULT_AUTH_STRATEGY = os.environ.get("DEFAULT_AUTH_STRATEGY", "github-oidc")
DEFAULT_TEAM_NAME = os.environ.get("DEFAULT_TEAM_NAME", "ci-publishers")
DEFAULT_SCOPE = os.environ.get("DEFAULT_SCOPE", "write:package")
DEFAULT_CONFIGURE_GITHUB = os.environ.get("DEFAULT_CONFIGURE_GITHUB", "false").lower() == "true"
SKIP_FORKS = os.environ.get("SKIP_FORKS", "true").lower() == "true"
SKIP_ARCHIVED = os.environ.get("SKIP_ARCHIVED", "true").lower() == "true"

CREDENTIALS_SECRET_NAME = os.environ["CREDENTIALS_SECRET_NAME"]
CREDENTIALS_DIR = os.environ["CREDENTIALS_DIR"]  # mounted Secret volume, see deployment.yaml
MANIFEST_NAME = os.environ["MANIFEST_NAME"]
HOMEPAGE_URL = os.environ["HOMEPAGE_URL"]
OWNER_ORG = os.environ["OWNER_ORG"]  # which org's settings page creates the App
ICON_URL = "https://itlusions.nl/assets/img/favicon.png"  # same icon itl.website uses - GitHub
# Apps have no manifest/API field for a logo (confirmed against GitHub's own docs), so this
# is only ever offered as a manual upload link on the create-app page, never set via API.
PUBLIC_BASE_URL = os.environ["PUBLIC_BASE_URL"]  # this receiver's own https:// Ingress host
MANAGERS_CONFIGMAP_NAME = os.environ["MANAGERS_CONFIGMAP_NAME"]


def kubectl(*args, input_text=None, check=True):
    result = subprocess.run(["kubectl", *args], capture_output=True, text=True, input=input_text)
    if check and result.returncode != 0:
        raise RuntimeError(f"kubectl {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout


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


def read_managers():
    """None if the ConfigMap doesn't exist at all yet (bootstrap case - nobody's been granted
    access, so the next authenticated visitor becomes the first manager) - distinct from an
    empty list, which `_require_manager` also treats as needing a bootstrap rather than a
    permanent lockout. Read straight from the API (not a mounted volume, unlike
    read_credential) since this is checked on every single /setup and /manage request - no
    propagation lag to account for, and the data is small enough that polling the API per
    request is fine."""
    # Bracket notation with a literal dot (jsonpath={.data['managers.json']}) silently returns
    # empty under kubectl's JSONPath implementation - confirmed live: exit 0, no error, just no
    # output, which made this look like "no managers yet" even when the ConfigMap had real data
    # and the bootstrap-written manager was never shown. The escaped-dot form is what actually
    # works: {.data.managers\.json}.
    out = kubectl(
        "get", "configmap", MANAGERS_CONFIGMAP_NAME, "-n", RELEASE_NAMESPACE,
        "-o", r"jsonpath={.data.managers\.json}", check=False,
    )
    if not out.strip():
        return None
    try:
        managers = json.loads(out)
        return managers if isinstance(managers, list) else None
    except json.JSONDecodeError:
        return None


def write_managers(managers: list) -> None:
    cm = {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": MANAGERS_CONFIGMAP_NAME, "namespace": RELEASE_NAMESPACE},
        "data": {"managers.json": json.dumps(sorted(set(m.strip() for m in managers if m.strip())))},
    }
    kubectl("apply", "-f", "-", input_text=json.dumps(cm))


def current_identity(handler) -> str:
    """The identity oauth2-proxy vouches for via its forwardAuth response headers
    (X-Auth-Request-Email, X-Auth-Request-User - configured in setup-auth.yaml's Middleware) -
    email preferred since it's what an admin is most likely to type when adding someone,
    falling back to the Keycloak username when the IdP didn't return an email claim. Empty
    string if this request didn't actually go through that gate (e.g. hit directly on a
    port-forward, bypassing Traefik) - _require_manager treats that as unauthenticated, not as
    "let it through". This is the DISPLAY form only - for authorization matching, use
    current_identity_candidates() below, since a manager entry seeded from GitHub (a login) and
    one typed by hand (usually an email) may both legitimately refer to the same person."""
    email = (handler.headers.get("X-Auth-Request-Email") or "").strip().lower()
    user = (handler.headers.get("X-Auth-Request-User") or "").strip()
    return email or user


def current_identity_candidates(handler) -> set:
    """Both the email AND the username oauth2-proxy forwards, lowercased - X-Auth-Request-User
    is Keycloak's preferred_username claim, which for a GitHub-brokered login is normally the
    GitHub login itself. A manager list entry can be either form (an admin typing an email on
    /manage, or a login seeded from list_org_owners()), so authorization checks against this
    whole set rather than against current_identity()'s single display-preferred string."""
    email = (handler.headers.get("X-Auth-Request-Email") or "").strip().lower()
    user = (handler.headers.get("X-Auth-Request-User") or "").strip().lower()
    return {c for c in (email, user) if c}


def slugify(repo_name: str) -> str:
    # Deterministic, mechanical - NOT the human-chosen short names existing integrations use
    # (e.g. "itl-cli-ci" for repo "ITL.ControlPlane.CLI") - automation needs a fixed rule, not
    # judgment. "ITL.Website" -> "itl-website".
    return re.sub(r"[^a-z0-9]+", "-", repo_name.lower()).strip("-")


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def app_jwt() -> str:
    """A short-lived JWT the App signs with its own private key, used only to mint installation
    access tokens (never sent to GitHub for anything else). Signed via the `openssl` CLI
    (confirmed present in this image - `openssl dgst -sign`) rather than pulling in PyJWT/
    cryptography: this image is stdlib-only Python with no pip install step, and adding one
    would mean new PyPI egress this pod's NetworkPolicy doesn't allow - openssl needs none."""
    app_id = (read_credential("app_id") or "").strip()
    pem = read_credential("pem") or ""
    now = int(time.time())
    header = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
    payload = _b64url(json.dumps({"iat": now - 60, "exp": now + 300, "iss": app_id}).encode())
    signing_input = f"{header}.{payload}".encode()
    with tempfile.NamedTemporaryFile(mode="w", suffix=".pem") as keyfile:
        keyfile.write(pem)
        keyfile.flush()
        result = subprocess.run(
            ["openssl", "dgst", "-sha256", "-sign", keyfile.name],
            input=signing_input, capture_output=True,
        )
    if result.returncode != 0:
        raise RuntimeError(f"openssl sign failed: {result.stderr.decode(errors='replace')}")
    return f"{header}.{payload}.{_b64url(result.stdout)}"


_installation_token_cache = {}  # org -> (token, expires_at_epoch)


def installation_token(org: str) -> str:
    """An installation access token scoped to this App's installation on `org` - lasts ~1h per
    GitHub, cached here (module-level, fine for this single long-running process) with a 60s
    safety margin so a request never straddles expiry mid-call."""
    cached = _installation_token_cache.get(org)
    if cached and cached[1] > time.time() + 60:
        return cached[0]
    jwt = app_jwt()
    req = urllib.request.Request(
        f"https://api.github.com/orgs/{org}/installation",
        headers={"Authorization": f"Bearer {jwt}", "Accept": "application/vnd.github+json"},
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        installation_id = json.loads(resp.read())["id"]
    req = urllib.request.Request(
        f"https://api.github.com/app/installations/{installation_id}/access_tokens",
        method="POST",
        headers={"Authorization": f"Bearer {jwt}", "Accept": "application/vnd.github+json"},
        data=b"",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        data = json.loads(resp.read())
    expires_at = calendar.timegm(time.strptime(data["expires_at"], "%Y-%m-%dT%H:%M:%SZ"))
    _installation_token_cache[org] = (data["token"], expires_at)
    return data["token"]


def list_org_owners(org: str) -> list:
    """GitHub logins with the org's 'admin' (Owner) role - needs the App's `members: read`
    permission. An App already installed before this permission was added to the manifest
    needs that permission change approved by an org admin on GitHub first (the same one-time
    consent GitHub requires for any permission grant) - until then this fails closed (empty
    list, logged, never raised) rather than blocking anything else on this page."""
    try:
        token = installation_token(org)
        req = urllib.request.Request(
            f"https://api.github.com/orgs/{org}/members?role=admin&per_page=100",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            return [m["login"] for m in json.loads(resp.read())]
    except Exception as e:  # noqa: BLE001 - best-effort org-owner lookup, never fatal
        print(f"list_org_owners({org!r}) failed: {e}", flush=True)
        return []


def list_team_members(org: str, team_slug: str) -> list:
    """Same `members: read` permission and same fail-closed behavior as list_org_owners."""
    try:
        token = installation_token(org)
        req = urllib.request.Request(
            f"https://api.github.com/orgs/{org}/teams/{team_slug}/members?per_page=100",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            return [m["login"] for m in json.loads(resp.read())]
    except Exception as e:  # noqa: BLE001 - best-effort team lookup, never fatal
        print(f"list_team_members({org!r}, {team_slug!r}) failed: {e}", flush=True)
        return []


TEAM_MANAGER_PREFIX = "team:"  # a managers.json entry like "team:ITlusions/platform" means
# "anyone currently on this GitHub team" - checked live via list_team_members() on every
# request, not expanded into individual logins at add-time, so team membership changes on
# GitHub take effect here immediately without anyone touching /manage again.


def manager_entry_matches(entry: str, candidates: set) -> bool:
    if entry.startswith(TEAM_MANAGER_PREFIX):
        org_slug = entry[len(TEAM_MANAGER_PREFIX):]
        if "/" not in org_slug:
            return False
        org, slug = org_slug.split("/", 1)
        members = {m.lower() for m in list_team_members(org, slug)}
        return bool(candidates & members)
    return entry.lower() in candidates


_directory_cache = {"at": 0.0, "data": None}
DIRECTORY_TTL_SECONDS = 300


def _github_paged(token: str, path: str) -> list:
    """Every page of a GitHub list endpoint (100 is the maximum page size)."""
    out, page = [], 1
    while True:
        sep = "&" if "?" in path else "?"
        req = urllib.request.Request(
            f"https://api.github.com{path}{sep}per_page=100&page={page}",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            batch = json.loads(resp.read())
        out.extend(batch)
        if len(batch) < 100:
            return out
        page += 1


def list_org_directory() -> list:
    """Members and teams of every allowed org, for the Add manager autocomplete - same
    `members: read` App permission as list_org_owners(). Cached for a few minutes so typing in
    the dialog doesn't hit GitHub per keystroke. An org whose lookup fails is just left out."""
    if not github_app_configured():
        return []
    if _directory_cache["data"] is not None and time.time() - _directory_cache["at"] < DIRECTORY_TTL_SECONDS:
        return _directory_cache["data"]
    entries = []
    for org in sorted(ALLOWED_ORGS):
        try:
            token = installation_token(org)
            members = _github_paged(token, f"/orgs/{org}/members")
            teams = _github_paged(token, f"/orgs/{org}/teams")
        except Exception as e:  # noqa: BLE001 - autocomplete is a convenience, never fatal
            print(f"list_org_directory({org!r}) failed: {e}", flush=True)
            continue
        entries += [{"kind": "user", "value": m["login"].lower(), "label": m["login"], "sub": org,
                     "avatar": m.get("avatar_url", "")} for m in members]
        entries += [{"kind": "team", "value": f"{org}/{t['slug']}", "label": t.get("name") or t["slug"],
                     "sub": f"{org}/{t['slug']}" + (f" - {t['description']}" if t.get("description") else ""),
                     "avatar": ""} for t in teams]
    _directory_cache.update(at=time.time(), data=entries)
    return entries


def list_installation_repos(org: str) -> list:
    """Repos this App's installation on `org` can actually see, via `GET
    /installation/repositories` scoped to that org's own installation token - needs no
    permission beyond having an installation at all (this just reflects what "All
    repositories" vs. a selected subset already covers), unlike the two lookups above."""
    try:
        token = installation_token(org)
        # 100 is GitHub's maximum page size - keep paging until total_count is reached, or
        # anything past the first 100 repos silently never shows up.
        names, page, total = [], 1, None
        while total is None or len(names) < total:
            req = urllib.request.Request(
                f"https://api.github.com/installation/repositories?per_page=100&page={page}",
                headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read())
            total = data.get("total_count", 0)
            batch = data.get("repositories", [])
            if not batch:
                break
            names.extend(r["name"] for r in batch)
            page += 1
        return sorted(names)
    except Exception as e:  # noqa: BLE001 - best-effort repo lookup, dropdown just falls back
        print(f"list_installation_repos({org!r}) failed: {e}", flush=True)
        return []


def ciintegration_exists(name: str) -> bool:
    result = subprocess.run(
        ["kubectl", "get", "ciintegration", name, "-n", CR_NAMESPACE],
        capture_output=True, text=True,
    )
    return result.returncode == 0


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
    result = subprocess.run(
        ["kubectl", "get", "ciintegration", "-n", CR_NAMESPACE, "-o", "json"],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        return []
    try:
        items = json.loads(result.stdout)["items"]
    except (json.JSONDecodeError, KeyError):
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
    result = subprocess.run(
        ["kubectl", "get", "ciintegration", name, "-n", namespace, "-o", "json"],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        return None
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError:
        return None


def patch_ciintegration_spec(namespace: str, name: str, spec_updates: dict) -> None:
    """Read-modify-replace (kubectl get + kubectl replace), not `kubectl patch` - the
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
    kubectl("replace", "-f", "-", input_text=json.dumps(cr))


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
    annotations["ci.itl.io/delete-requested-at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    cr.pop("status", None)
    kubectl("replace", "-f", "-", input_text=json.dumps(cr))


AUDIT_CONFIGMAP_NAME = os.environ.get("AUDIT_CONFIGMAP_NAME", "")
AUDIT_MAX_ENTRIES = 500
_audit_lock = threading.Lock()


def read_audit() -> list:
    """Newest first. Same escaped-dot jsonpath as read_managers() - bracket notation with a
    literal dot silently returns nothing under kubectl's JSONPath."""
    if not AUDIT_CONFIGMAP_NAME:
        return []
    out = kubectl("get", "configmap", AUDIT_CONFIGMAP_NAME, "-n", RELEASE_NAMESPACE,
                  "-o", r"jsonpath={.data.audit\.json}", check=False)
    try:
        entries = json.loads(out) if out.strip() else []
    except json.JSONDecodeError:
        return []
    return entries if isinstance(entries, list) else []


def append_audit(who: str, action: str, target: str) -> None:
    """Records one change made through the portal. Best-effort: a failed audit write is
    logged but never undoes or blocks the change itself. Capped at AUDIT_MAX_ENTRIES so the
    ConfigMap stays far below its 1 MiB limit."""
    if not AUDIT_CONFIGMAP_NAME:
        return
    entry = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "who": who or "system",
             "action": action, "target": target}
    with _audit_lock:
        try:
            entries = [entry] + read_audit()
            cm = {
                "apiVersion": "v1", "kind": "ConfigMap",
                "metadata": {"name": AUDIT_CONFIGMAP_NAME, "namespace": RELEASE_NAMESPACE},
                "data": {"audit.json": json.dumps(entries[:AUDIT_MAX_ENTRIES])},
            }
            kubectl("apply", "-f", "-", input_text=json.dumps(cm))
        except Exception as e:  # noqa: BLE001 - see docstring
            print(f"audit write failed ({action} {target}): {e}", flush=True)


def _github_app_request(method: str, path: str, jwt: str = None):
    req = urllib.request.Request(
        f"https://api.github.com{path}", method=method, data=b"" if method == "POST" else None,
        headers={"Authorization": f"Bearer {jwt or app_jwt()}", "Accept": "application/vnd.github+json"},
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        body = resp.read()
        return json.loads(body) if body else None


def list_webhook_deliveries(limit: int = 30):
    """GitHub's own record of every webhook it sent this App, enriched with each delivery's
    repo and the receiver's actual response text (from the per-delivery detail call, run in
    parallel). None when the App isn't configured or GitHub can't be reached."""
    if not github_app_configured():
        return None
    try:
        jwt = app_jwt()
        deliveries = _github_app_request("GET", f"/app/hook/deliveries?per_page={limit}", jwt) or []
    except Exception as e:  # noqa: BLE001 - status page, must still render
        print(f"list_webhook_deliveries failed: {e}", flush=True)
        return None

    def enrich(d):
        try:
            detail = _github_app_request("GET", f"/app/hook/deliveries/{d['id']}", jwt) or {}
            payload = (detail.get("request") or {}).get("payload") or {}
            subject = ((payload.get("repository") or {}).get("full_name")
                       or ((payload.get("installation") or {}).get("account") or {}).get("login") or "")
            response = (detail.get("response") or {}).get("payload") or ""
        except Exception:  # noqa: BLE001 - show the delivery without its detail
            subject, response = "", ""
        return {**d, "subject": subject, "response": response if isinstance(response, str) else json.dumps(response)}

    with ThreadPoolExecutor(max_workers=8) as pool:
        return list(pool.map(enrich, deliveries))


def redeliver_webhook(delivery_id: str) -> None:
    _github_app_request("POST", f"/app/hook/deliveries/{int(delivery_id)}/attempts")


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
    kubectl("apply", "-f", "-", input_text=json.dumps(manifest))


_RUN_LABEL = "app.kubernetes.io/name=ci-integration-reconciler"


def list_recent_reconciler_runs(limit: int = 10) -> list:
    """Recent runs of the existing ci-integration-reconciler CronJob, not an invented
    in-memory event log in this process - a ring buffer here would only ever reflect one pod's
    uptime (lost on every restart/rollout) and wouldn't show anything the reconciler itself
    did on its own schedule, which is most of what actually provisions a CR after this
    receiver applies it. Label confirmed live: app.kubernetes.io/name=ci-integration-
    reconciler (set by the CronJob's own pod template, same across every Job it spawns)."""
    result = subprocess.run(
        ["kubectl", "get", "jobs", "-n", CR_NAMESPACE,
         "-l", "app.kubernetes.io/name=ci-integration-reconciler",
         "--sort-by=.metadata.creationTimestamp", "-o", "json"],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        return []
    try:
        items = json.loads(result.stdout)["items"]
    except (json.JSONDecodeError, KeyError):
        return []
    # Why a run failed, for the Activity list: one pod query for all runs, newest pod per Job.
    reasons = {}
    pods = subprocess.run(
        ["kubectl", "get", "pods", "-n", CR_NAMESPACE, "-l", _RUN_LABEL, "--sort-by=.metadata.creationTimestamp", "-o", "json"],
        capture_output=True, text=True)
    if pods.returncode == 0:
        try:
            for pod in json.loads(pods.stdout).get("items", []):
                job = pod.get("metadata", {}).get("labels", {}).get("job-name", "")
                for cs in pod.get("status", {}).get("containerStatuses", []):
                    term = (cs.get("state") or {}).get("terminated")
                    if term and term.get("exitCode"):
                        reasons[job] = f"exit {term.get('exitCode')}" + (f" · {term['reason']}" if term.get("reason") else "")
        except (json.JSONDecodeError, KeyError):
            pass
    out = []
    for item in items[-limit:]:
        status = item.get("status", {})
        if status.get("succeeded"):
            outcome = "succeeded"
        elif status.get("failed"):
            outcome = "failed"
        else:
            outcome = "running"
        name = item.get("metadata", {}).get("name", "")
        out.append({
            "name": name,
            "startTime": status.get("startTime", ""),
            "completionTime": status.get("completionTime", ""),
            "outcome": outcome,
            "reason": reasons.get(name, "") if outcome == "failed" else "",
        })
    out.reverse()  # most recent first
    return out


_RUN_NAME_RE = re.compile(r"^[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?$")
RUN_LOG_TAIL_LINES = 500


def _kubectl_run(*args: str, timeout: int = 20) -> subprocess.CompletedProcess:
    return subprocess.run(["kubectl", *args], capture_output=True, text=True, timeout=timeout)


def get_reconciler_run(name: str):
    """One reconciler Job with its pod and log tail, or None. Only Jobs carrying the
    reconciler's own label are ever returned - the receiver's Role covers every Job in the
    namespace, so this label check is what keeps the Activity page from becoming a viewer
    (or, via delete_reconciler_runs, a remover) of other Jobs."""
    if not _RUN_NAME_RE.match(name or ""):
        return None
    res = _kubectl_run("get", "job", name, "-n", CR_NAMESPACE, "-o", "json")
    if res.returncode != 0:
        return None
    try:
        job = json.loads(res.stdout)
    except json.JSONDecodeError:
        return None
    if job.get("metadata", {}).get("labels", {}).get("app.kubernetes.io/name") != "ci-integration-reconciler":
        return None
    status = job.get("status", {})
    outcome = "succeeded" if status.get("succeeded") else "failed" if status.get("failed") else "running"
    pod_name, pod_phase, exit_info, container, logs = "", "", "", "", ""
    pods = _kubectl_run("get", "pods", "-n", CR_NAMESPACE, "-l", f"job-name={name}",
                        "--sort-by=.metadata.creationTimestamp", "-o", "json")
    try:
        pod_items = json.loads(pods.stdout).get("items", []) if pods.returncode == 0 else []
    except json.JSONDecodeError:
        pod_items = []
    if pod_items:
        pod = pod_items[-1]
        pod_name = pod["metadata"]["name"]
        pod_phase = pod.get("status", {}).get("phase", "")
        containers = pod.get("spec", {}).get("containers", [])
        container = containers[0]["name"] if containers else ""
        for cs in pod.get("status", {}).get("containerStatuses", []):
            term = (cs.get("state") or {}).get("terminated")
            if cs.get("name") == container and term:
                exit_info = f"exit code {term.get('exitCode')}" + (f" ({term['reason']})" if term.get("reason") else "")
        log_args = ["logs", pod_name, "-n", CR_NAMESPACE, f"--tail={RUN_LOG_TAIL_LINES}"] + (["-c", container] if container else [])
        log_res = _kubectl_run(*log_args)
        logs = log_res.stdout if log_res.returncode == 0 else f"(logs unavailable: {log_res.stderr.strip()[:200]})"
    return {
        "name": name, "outcome": outcome, "startTime": status.get("startTime", ""),
        "completionTime": status.get("completionTime", ""), "created": job["metadata"].get("creationTimestamp", ""),
        "conditions": [f"{c.get('type')}: {c.get('reason', '') or c.get('status', '')}" for c in status.get("conditions", [])],
        "message": next((c.get("message", "") for c in status.get("conditions", []) if c.get("message")), ""),
        "attempts": len(pod_items), "failedPods": status.get("failed", 0),
        "pod": pod_name, "podPhase": pod_phase, "exit": exit_info, "logs": logs,
    }


def delete_reconciler_runs(names: list) -> tuple:
    """Delete finished reconciler Jobs (their pods and logs go with them). Never a running
    Job, never a Job without the reconciler label. Returns (deleted, skipped)."""
    deleted, skipped = [], []
    for name in names:
        run = get_reconciler_run(name)
        if run is None or run["outcome"] == "running":
            skipped.append(name)
            continue
        res = _kubectl_run("delete", "job", name, "-n", CR_NAMESPACE, "--wait=false")
        (deleted if res.returncode == 0 else skipped).append(name)
    return deleted, skipped


def provision_repo(owner_login: str, repo_name: str) -> tuple:
    """The one CR-creation sequence shared by the webhook handler (automatic, on `repository:
    created`) and /manage/reprovision (manual, for a repo that pre-dates the App install or
    whose webhook delivery was missed) - same mechanical clientId/username derivation, same
    idempotent skip-if-exists check, so a repo onboarded either way ends up identical. Returns
    (created: bool, message: str)."""
    slug = slugify(repo_name)
    client_id = f"{slug}-ci"
    username = f"{slug}-ci-bot"
    if ciintegration_exists(client_id):
        return False, f"CIIntegration {client_id!r} already exists, skipping"
    create_ciintegration(client_id, username, owner_login, repo_name)
    return True, (
        f"created CIIntegration {client_id!r} for {owner_login}/{repo_name} "
        f"(authStrategy={DEFAULT_AUTH_STRATEGY!r}) - the crd-path reconciler will provision "
        f"write+read Authorized Integrations on its next scheduled pass"
    )


def github_app_manifest() -> dict:
    return {
        "name": MANIFEST_NAME,
        "url": HOMEPAGE_URL,
        # GitHub renders this as Markdown on the App's own public page
        # (github.com/apps/<slug>) - worth being explicit here since that's the one place an
        # org admin reviewing installs sees *why* this App exists, with no other context.
        "description": (
            "Zero-touch onboarding for **OIDC Trusted Publishing and Consuming** - Zero "
            "Trust, no secrets to manage.\n\n"
            "Watches for new repositories in this org and automatically provisions their CI "
            "access: a workflow exchanges its short-lived GitHub Actions OIDC token for "
            "credentials on the fly, instead of a static npm/PyPI/Docker token sitting in a "
            "repo secret to leak or rotate.\n\n"
            "Permissions are read-only - `metadata` to receive the `repository` event, "
            "`members` to look up org owners/teams for this receiver's own admin-access list. "
            "It never calls the GitHub API with write access; provisioning happens through "
            "this cluster's own RBAC, not through the App."
        ),
        "hook_attributes": {"url": f"{PUBLIC_BASE_URL}/github-webhook"},
        "redirect_url": f"{PUBLIC_BASE_URL}/github-app-callback",
        # GitHub redirects here once an org admin finishes installing the App, instead of just
        # dropping them back on GitHub's own page - closes the loop into our own status/manage
        # view instead of leaving "did that actually work?" unanswered.
        "setup_url": f"{PUBLIC_BASE_URL}/manage",
        "public": False,
        # "repository" needs only Metadata:read (every App has that by default) to receive it -
        # confirmed against GitHub's own webhook-events reference, not assumed. No write
        # permissions requested at all: this App only ever reads events and applies a
        # CIIntegration CR via this cluster's own RBAC, never calls the GitHub API as the App.
        "default_events": ["repository"],
        # "members: read" lets list_org_owners()/list_team_members() work (used to default- and
        # live-authorize /setup and /manage access) - an App already installed BEFORE this
        # permission was added needs an org admin to approve the permission change on GitHub
        # first (the same one-time consent GitHub requires for any permission grant); until
        # then those lookups just fail closed (empty), logged, never blocking anything else.
        # "contents: read" lets package discovery read Chart.yaml / Dockerfile / pyproject.toml
        # (same one-time approval on an already-installed App; until then the Packages page
        # shows the registry side and a banner for the source side).
        "default_permissions": {"metadata": "read", "members": "read", "contents": "read"},
    }


def exchange_manifest_code(code: str) -> dict:
    req = urllib.request.Request(
        f"https://api.github.com/app-manifests/{code}/conversions",
        method="POST",
        headers={"Accept": "application/vnd.github+json"},
        data=b"",
    )
    with urllib.request.urlopen(req) as resp:
        return json.loads(resp.read())


def store_app_credentials(creds: dict) -> None:
    """`creds` is the normalized shape this receiver itself uses everywhere else - app_id,
    client_id, client_secret, webhook_secret, pem, slug - not GitHub's raw manifest-conversion
    response shape (which spells the first one `id`). Two callers build this dict differently
    (the manifest flow, from GitHub's response; manual import, straight from an admin's form)
    but both end up writing the exact same Secret shape through here."""
    # --from-literal (not --from-file) for pem: it's multi-line, and --from-file reads the
    # exact file content either way - but input_text can't double as "stdin for one Job AND a
    # file on disk" in one subprocess call, so build a literal apply manifest instead, same
    # idempotent apply (not create) this script already uses for CIIntegration CRs.
    secret = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": CREDENTIALS_SECRET_NAME, "namespace": RELEASE_NAMESPACE},
        "type": "Opaque",
        "stringData": {
            "app_id": str(creds["app_id"]),
            "client_id": creds["client_id"],
            "client_secret": creds["client_secret"],
            "webhook_secret": creds["webhook_secret"],
            "pem": creds["pem"],
            # Not secret (it's the App's public URL slug), but kept alongside the rest since
            # it's only ever needed right after app_id - lets install_url() below redirect
            # straight to this exact App's install page without a second GitHub API round
            # trip just to look the slug up again.
            "slug": creds["slug"],
        },
    }
    kubectl("apply", "-f", "-", input_text=json.dumps(secret))


def install_url(known_slug: str = None) -> str:
    slug = known_slug if known_slug is not None else (read_credential("slug") or "").strip()
    return f"https://github.com/apps/{slug}/installations/new"


def resolve_org_ids(orgs) -> dict:
    """org login -> numeric GitHub id, via the plain public GET /orgs/{org} (no auth needed
    for a public org) - lets the confirmation page link each checkbox straight at that one
    org's own install-consent screen (?target_id=...) instead of GitHub's generic
    account-switcher, without this receiver ever holding a user token to do it as them.
    Best-effort: an org that fails to resolve (private, renamed, lookup error) just falls back
    to the generic install_url() for that checkbox - never blocks rendering the page."""
    ids = {}
    for org in orgs:
        try:
            req = urllib.request.Request(
                f"https://api.github.com/orgs/{org}", headers={"Accept": "application/vnd.github+json"}
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                ids[org] = json.loads(resp.read())["id"]
        except Exception:  # noqa: BLE001 - best-effort, see docstring
            pass
    return ids


def install_url_for_org(org: str, org_ids: dict, known_slug: str = None) -> str:
    slug = known_slug if known_slug is not None else (read_credential("slug") or "").strip()
    org_id = org_ids.get(org)
    if org_id is None:
        return f"https://github.com/apps/{slug}/installations/new"
    return f"https://github.com/apps/{slug}/installations/new/permissions?target_id={org_id}"


# UI layer - implements the "CI Onboarding Portal" design (claude.ai design project, pages:
# landing, setup, dashboard, overview, integrations, re-provision, activity, managers,
# configuration, integration detail). Same brand tokens as itl.website (#ffc451 accent,
# Raleway/Roboto) plus the sibling admin tool's dark header/orange active-item convention.
# Hand-written CSS only, no design-system bundle: this pod is stdlib-only Python and the
# browser-side <link>s below are the only external fetches (fonts + Bootstrap Icons).
_PAGE_STYLE = """
  <link href="https://fonts.googleapis.com" rel="preconnect">
  <link href="https://fonts.googleapis.com/css2?family=Roboto:wght@400;500;700&family=Raleway:wght@600;700;800&family=JetBrains+Mono:wght@400;500&display=swap" rel="stylesheet">
  <link href="https://cdn.jsdelivr.net/npm/bootstrap-icons@1.11.3/font/bootstrap-icons.min.css" rel="stylesheet">
  <style>
    :root {
      --font: "Roboto", system-ui, -apple-system, "Segoe UI", sans-serif;
      --heading-font: "Raleway", sans-serif;
      --mono: "JetBrains Mono", ui-monospace, SFMono-Regular, Consolas, monospace;
      --accent: #ffc451; --accent-dark: #f0ad1f; --ink: #1d1d1d; --text: #3f3f3f; --muted: #7a7a7a;
      --header-bg: #2d2d2d; --header-input: #3a3a3a; --line: #e6e6e6; --line-soft: #f0f0f0;
      --surface: #ffffff; --canvas: #ffffff; --sidebar-bg: #fafafa; --hover: #f2f2f2;
      --active-bg: #ffe8de; --active-text: #d63600;
      --green: #1e7e34; --green-bg: #e3f4e6; --green-bar: #3f9a52;
      --red: #c42b1c; --red-bg: #fde7e5; --amber: #9a6700; --amber-bg: #fff2cc;
      --link: #1f6feb;
      --topbar-h: 48px;
    }
    * { box-sizing: border-box; }
    html, body { margin: 0; }
    body { font-family: var(--font); color: var(--text); background: var(--canvas); font-size: 14px; line-height: 1.45; }
    a { color: var(--link); text-decoration: none; }
    a:hover { text-decoration: underline; }
    h1, h2, h3 { font-family: var(--heading-font); color: var(--ink); margin: 0; }
    h1 { font-size: 1.55rem; font-weight: 700; }
    h2 { font-size: 1.15rem; font-weight: 700; }
    h3 { font-size: 1rem; font-weight: 700; }
    code, .code { font-family: var(--mono); font-size: .78rem; background: #f3f3f3; color: #333;
      padding: .1rem .4rem; border-radius: 3px; }
    .muted { color: var(--muted); }
    .small { font-size: .82rem; }
    .mono { font-family: var(--mono); }

    /* ── Top bar ─────────────────────────────────────── */
    .topbar { position: fixed; top: 0; left: 0; right: 0; height: var(--topbar-h); z-index: 100;
      background: var(--header-bg); display: flex; align-items: center; gap: 14px; padding: 0 16px; }
    .brand { display: flex; align-items: center; gap: 8px; color: #fff; font-family: var(--heading-font);
      font-weight: 800; font-size: 1.02rem; white-space: nowrap; }
    .brand:hover { text-decoration: none; }
    .brand i { color: var(--accent); font-size: 1.15rem; }
    .org-chip { display: inline-flex; align-items: center; gap: 6px; color: #e9e9e9; font-size: .8rem;
      border: 1px solid #555; border-radius: 4px; padding: 3px 9px; white-space: nowrap; }
    .top-search { flex: 0 1 320px; display: flex; align-items: center; gap: 8px; background: var(--header-input);
      border-radius: 4px; padding: 0 10px; height: 30px; }
    .top-search i { color: #aaa; font-size: .8rem; }
    .top-search input { flex: 1; min-width: 0; background: transparent; border: 0; outline: 0; color: #fff; font: inherit; font-size: .82rem; }
    .top-search input::placeholder { color: #a5a5a5; }
    .top-right { margin-left: auto; display: flex; align-items: center; gap: 12px; color: #eee; font-size: .82rem; }
    .top-right a { color: #eee; }
    .avatar { width: 26px; height: 26px; border-radius: 50%; background: var(--accent); color: #1d1d1d;
      display: inline-flex; align-items: center; justify-content: center; font-weight: 700; font-size: .7rem; }

    /* ── App layout ──────────────────────────────────── */
    .layout { display: flex; padding-top: var(--topbar-h); min-height: 100vh; }
    .sidebar { width: 172px; flex-shrink: 0; background: var(--sidebar-bg); border-right: 1px solid var(--line);
      position: sticky; top: var(--topbar-h); height: calc(100vh - var(--topbar-h)); overflow-y: auto; padding: 10px 0; }
    .side-link { display: flex; align-items: center; gap: 10px; padding: 7px 16px; color: var(--text);
      border-left: 3px solid transparent; font-size: .88rem; }
    .side-link i { width: 16px; text-align: center; color: #666; }
    .side-link:hover { background: var(--hover); text-decoration: none; }
    .side-link.active { background: var(--active-bg); color: var(--active-text); border-left-color: var(--active-text); font-weight: 600; }
    .side-link.active i { color: var(--active-text); }
    .side-label { font-size: .66rem; font-weight: 700; letter-spacing: .06em; text-transform: uppercase;
      color: #9a9a9a; padding: 14px 16px 4px; }
    .content { flex: 1; min-width: 0; padding: 18px 24px 40px; }
    .page-head { display: flex; align-items: flex-end; justify-content: space-between; gap: 16px; flex-wrap: wrap; margin-bottom: 16px; }
    .eyebrow { font-size: .78rem; color: var(--muted); margin-bottom: 2px; }
    .actions { display: flex; gap: 8px; flex-wrap: wrap; }
    .flash { display: flex; gap: 8px; align-items: flex-start; background: #fff8e6; border: 1px solid #ffe2a1;
      border-radius: 6px; padding: 9px 12px; margin-bottom: 14px; font-size: .86rem; color: #5a4300; }

    /* ── Buttons & form controls ─────────────────────── */
    .btn { display: inline-flex; align-items: center; gap: 6px; padding: 7px 14px; border-radius: 4px; border: 1px solid transparent;
      background: var(--accent); color: #1d1d1d; font: inherit; font-weight: 600; font-size: .84rem; cursor: pointer; white-space: nowrap; }
    .btn:hover { background: var(--accent-dark); text-decoration: none; }
    .btn-outline { background: #fff; border-color: #d4d4d4; color: var(--text); font-weight: 500; }
    .btn-outline:hover { background: var(--hover); }
    .btn-ghost { background: #ececec; color: var(--text); font-weight: 500; }
    .btn-ghost:hover { background: #e0e0e0; }
    .btn-sm { padding: 4px 10px; font-size: .78rem; }
    .btn[disabled] { opacity: .5; cursor: not-allowed; }
    input[type=text], input[type=email], select, textarea { font: inherit; font-size: .86rem; color: var(--ink);
      border: 1px solid #cfcfcf; border-radius: 4px; padding: 6px 9px; background: #fff; }
    input[type=text]:focus, select:focus, textarea:focus { outline: none; border-color: var(--active-text); }
    label.field { display: flex; flex-direction: column; gap: 4px; font-size: .78rem; color: var(--muted); }
    .check { display: inline-flex; align-items: center; gap: 6px; font-size: .86rem; color: var(--text); }
    .check input { accent-color: var(--active-text); }
    .inline-form { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
    .inline-form input[type=text] { flex: 1; min-width: 200px; }
    .form-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px 16px; max-width: 640px; }
    .form-grid select, .form-grid input { width: 100%; }

    /* ── Cards, tiles, tables, pills ─────────────────── */
    .card { background: var(--surface); border: 1px solid var(--line); border-radius: 6px; padding: 16px 18px; }
    .card + .card { margin-top: 14px; }
    .card-title { display: flex; justify-content: space-between; align-items: center; gap: 10px; margin-bottom: 12px; }
    .grid-2 { display: grid; grid-template-columns: minmax(0, 1.35fr) minmax(0, 1fr); gap: 14px; margin-top: 14px; }
    .grid-2 > .card + .card { margin-top: 0; }
    .tiles { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; }
    .tile { background: #fff; border: 1px solid var(--line); border-left: 4px solid var(--accent); border-radius: 4px; padding: 12px 14px; }
    .tile.green { border-left-color: var(--green-bar); }
    .tile.red { border-left-color: var(--red); }
    .tile-label { font-size: .68rem; font-weight: 700; letter-spacing: .05em; text-transform: uppercase; color: #8a8a8a; }
    .tile-value { font-family: var(--heading-font); font-weight: 800; font-size: 1.6rem; color: var(--ink); line-height: 1.2; margin-top: 4px; }
    .tile.red .tile-value { color: var(--red); }
    .tile-sub { font-size: .76rem; color: var(--muted); }
    table.data { width: 100%; border-collapse: collapse; font-size: .86rem; }
    table.data th { text-align: left; font-size: .68rem; font-weight: 700; letter-spacing: .05em; text-transform: uppercase;
      color: #8a8a8a; background: #fafafa; padding: 8px 10px; border-bottom: 1px solid var(--line); }
    table.data td { padding: 8px 10px; border-bottom: 1px solid var(--line-soft); vertical-align: middle; }
    table.data tr:hover td { background: #fcfcfc; }
    table.kv th { width: 34%; }
    .pill { display: inline-block; font-size: .66rem; font-weight: 700; letter-spacing: .04em; text-transform: uppercase;
      padding: 2px 8px; border-radius: 10px; white-space: nowrap; }
    .pill-green { background: var(--green-bg); color: var(--green); }
    .pill-red { background: var(--red-bg); color: var(--red); }
    .pill-amber { background: var(--amber-bg); color: var(--amber); }
    .pill-neutral { background: #eeeeee; color: #555; }
    .dot { width: 7px; height: 7px; border-radius: 50%; display: inline-block; flex-shrink: 0; background: #aaa; }
    .dot.green { background: var(--green-bar); } .dot.red { background: var(--red); } .dot.amber { background: #e0a100; }
    .filters { display: flex; gap: 8px; margin-bottom: 12px; flex-wrap: wrap; }
    .filters .search { flex: 1; min-width: 220px; display: flex; align-items: center; gap: 8px; border: 1px solid #cfcfcf;
      border-radius: 4px; padding: 0 10px; background: #fff; }
    .filters .search input { border: 0; flex: 1; padding: 7px 0; }
    .filters .search i { color: #999; }

    /* Dashboard widgets */
    .bars { display: flex; align-items: flex-end; gap: 4px; height: 120px; margin-top: 6px; }
    .bar { flex: 1; min-width: 6px; max-width: 28px; background: var(--green-bar); border-radius: 2px 2px 0 0; }
    .bar.failed { background: var(--red); } .bar.running { background: #e0a100; }
    .bar-axis { display: flex; justify-content: space-between; font-size: .7rem; color: #999; margin-top: 6px; }
    .legend { display: flex; gap: 12px; font-size: .74rem; color: var(--muted); }
    .legend span::before { content: ""; display: inline-block; width: 8px; height: 8px; border-radius: 2px; margin-right: 5px; background: var(--green-bar); }
    .legend span.l-failed::before { background: var(--red); }
    .attn { display: flex; align-items: flex-start; gap: 10px; padding: 9px 0; border-bottom: 1px solid var(--line-soft); }
    .attn:last-child { border-bottom: 0; }
    .attn > i { font-size: 1rem; margin-top: 1px; }
    .attn .a-body { flex: 1; min-width: 0; }
    .attn .a-title { font-weight: 600; color: var(--ink); }
    .attn .a-sub { font-size: .78rem; color: var(--muted); overflow-wrap: anywhere; }
    .list-row { display: flex; justify-content: space-between; gap: 10px; padding: 7px 0; border-bottom: 1px solid var(--line-soft); font-size: .86rem; }
    .list-row:last-child { border-bottom: 0; }
    .dist { margin-bottom: 10px; }
    .dist-head { display: flex; justify-content: space-between; font-size: .82rem; }
    .dist-track { height: 5px; background: #f1f1f1; border-radius: 3px; margin-top: 4px; }
    .dist-fill { height: 100%; background: var(--accent); border-radius: 3px; }

    /* Essentials grids */
    .ess { display: grid; grid-template-columns: repeat(var(--cols, 3), minmax(0, 1fr)); gap: 0 24px; }
    .ess > div { padding: 8px 0; border-bottom: 1px solid var(--line-soft); min-width: 0; }
    .ess dt { font-size: .66rem; font-weight: 700; letter-spacing: .05em; text-transform: uppercase; color: #8a8a8a; }
    .ess dd { margin: 2px 0 0; color: var(--ink); overflow-wrap: anywhere; }
    .band { border-bottom: 1px solid var(--line); margin: 0 -24px 16px; padding: 0 24px 14px; }

    /* Re-provision picker */
    .picker { border: 1px solid var(--line); border-radius: 6px; max-width: 560px; }
    .picker-head { padding: 10px 14px; border-bottom: 1px solid var(--line); font-weight: 600; color: var(--ink);
      display: flex; justify-content: space-between; align-items: center; }
    .picker-body { max-height: 420px; overflow-y: auto; padding: 6px 0; }
    .picker-group { font-size: .68rem; font-weight: 700; letter-spacing: .05em; text-transform: uppercase; color: #999;
      margin: 8px 14px 4px; padding-left: 8px; border-left: 3px solid var(--accent); }
    .picker-row { display: flex; align-items: center; gap: 9px; padding: 5px 14px 5px 24px; cursor: pointer; }
    .picker-row:hover { background: #fffaf0; }
    .picker-row input { accent-color: var(--active-text); }

    /* Dialogs, search palette, notifications */
    dialog.modal { border: 0; border-radius: 8px; padding: 0; width: min(520px, calc(100vw - 32px)); color: var(--text);
      box-shadow: 0 24px 64px rgba(0,0,0,.28); }
    dialog.modal::backdrop { background: rgba(20,20,20,.45); }
    .modal-head { display: flex; justify-content: space-between; align-items: center; padding: 14px 18px; border-bottom: 1px solid var(--line); }
    .modal-body { padding: 16px 18px; }
    .modal-body p:first-child { margin-top: 0; }
    .modal-foot { display: flex; justify-content: flex-end; gap: 8px; padding: 12px 18px; border-top: 1px solid var(--line); background: #fafafa; border-radius: 0 0 8px 8px; }
    .modal .x { background: none; border: 0; font-size: 1.05rem; cursor: pointer; color: #777; padding: 2px 6px; }
    .modal .danger-note { background: var(--red-bg); color: #7a1a10; border-radius: 4px; padding: 9px 11px; font-size: .84rem; }
    .btn-danger { background: var(--red); color: #fff; }
    .btn-danger:hover { background: #a32317; }
    .segmented { display: inline-flex; border: 1px solid #d4d4d4; border-radius: 4px; overflow: hidden; margin-bottom: 12px; }
    .segmented label { padding: 5px 12px; font-size: .82rem; cursor: pointer; }
    .segmented input { display: none; }
    .segmented label:has(input:checked) { background: var(--active-bg); color: var(--active-text); font-weight: 600; }
    .preview-list { max-height: 260px; overflow-y: auto; border: 1px solid var(--line); border-radius: 4px; }
    .preview-list div { display: flex; justify-content: space-between; gap: 10px; padding: 6px 10px; border-bottom: 1px solid var(--line-soft); font-size: .84rem; }
    dialog.modal { overflow: visible; }
    .ac-wrap { position: relative; }
    .ac-list { position: absolute; left: 0; right: 0; top: calc(100% + 4px); background: #fff; border: 1px solid var(--line);
      border-radius: 4px; box-shadow: 0 10px 28px rgba(0,0,0,.14); max-height: 260px; overflow-y: auto; z-index: 5; }
    .ac-item { display: flex; align-items: center; gap: 9px; padding: 7px 10px; cursor: pointer; color: var(--text); font-size: .86rem; }
    .ac-item img { width: 22px; height: 22px; border-radius: 50%; }
    .ac-item i { width: 22px; text-align: center; color: #777; }
    .ac-item .sub { margin-left: auto; color: var(--muted); font-size: .76rem; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; max-width: 55%; }
    .ac-item.sel { background: var(--active-bg); color: var(--active-text); }
    .ac-item.disabled { opacity: .5; cursor: default; }
    .ac-empty { padding: 9px 10px; color: var(--muted); font-size: .82rem; }
    dialog.palette { width: min(600px, calc(100vw - 32px)); margin-top: 12vh; }
    .palette input { width: 100%; border: 0; border-bottom: 1px solid var(--line); border-radius: 8px 8px 0 0; padding: 14px 16px; font-size: .95rem; }
    .palette input:focus { border-color: var(--line); }
    .pal-list { max-height: 360px; overflow-y: auto; padding: 6px 0; }
    .pal-group { font-size: .66rem; font-weight: 700; letter-spacing: .06em; text-transform: uppercase; color: #9a9a9a; padding: 8px 16px 4px; }
    .pal-item { display: flex; align-items: center; gap: 10px; padding: 7px 16px; color: var(--text); font-size: .88rem; }
    .pal-item .sub { margin-left: auto; color: var(--muted); font-size: .78rem; }
    .pal-item.sel, .pal-item:hover { background: var(--active-bg); color: var(--active-text); text-decoration: none; }
    .kbd { font-family: var(--mono); font-size: .66rem; border: 1px solid #5a5a5a; border-radius: 3px; padding: 0 5px; color: #bbb; }
    .bell { position: relative; background: none; border: 0; color: #eee; cursor: pointer; font-size: 1rem; padding: 4px; }
    .bell .count { position: absolute; top: -2px; right: -4px; background: var(--red); color: #fff; font-size: .6rem; font-weight: 700;
      border-radius: 8px; padding: 0 4px; line-height: 14px; min-width: 14px; text-align: center; }
    .notif { position: absolute; top: calc(var(--topbar-h) - 4px); right: 16px; width: 340px; background: #fff; color: var(--text);
      border: 1px solid var(--line); border-radius: 6px; box-shadow: 0 12px 32px rgba(0,0,0,.18); z-index: 120; }
    .notif-head { padding: 10px 14px; border-bottom: 1px solid var(--line); font-weight: 600; color: var(--ink); }
    .notif a { display: flex; gap: 10px; padding: 9px 14px; color: var(--text); border-bottom: 1px solid var(--line-soft); font-size: .84rem; }
    .notif a:hover { background: var(--hover); text-decoration: none; }
    .notif .n-sub { font-size: .76rem; color: var(--muted); }
    .side-badge { margin-left: auto; background: var(--red); color: #fff; font-size: .62rem; font-weight: 700; border-radius: 8px; padding: 0 6px; line-height: 16px; }

    /* Integration detail - layout A: header + horizontal tabs */
    .back { font-size: .82rem; }
    .detail-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 16px; flex-wrap: wrap;
      border-bottom: 1px solid var(--line); margin: 0 -24px; padding: 6px 24px 0; }
    .detail-head h1 { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; font-size: 1.45rem; margin-top: 4px; }
    .detail-sub { font-size: .8rem; color: var(--muted); margin: 2px 0 12px; display: flex; align-items: center; gap: 6px; }
    .tabs { display: flex; gap: 22px; border-bottom: 1px solid var(--line); margin: 0 -24px 18px; padding: 0 24px; overflow-x: auto; }
    .tab { display: inline-flex; align-items: center; gap: 6px; padding: 10px 0 9px; color: #555; font-size: .86rem;
      border-bottom: 2px solid transparent; white-space: nowrap; }
    .tab:hover { color: var(--ink); text-decoration: none; }
    .tab.active { color: var(--ink); font-weight: 600; border-bottom-color: var(--accent); }
    .tab-body { max-width: 960px; }
    .banner { display: flex; align-items: flex-start; gap: 9px; border-radius: 4px; padding: 10px 12px; margin-bottom: 16px; font-size: .86rem; }
    .banner i { margin-top: 1px; }
    .banner.bad { background: var(--red-bg); color: #7a1a10; } .banner.bad i { color: var(--red); }
    .banner.good { background: var(--green-bg); color: #1b4d26; } .banner.good i { color: var(--green-bar); }
    .banner.wait { background: var(--amber-bg); color: #5a4300; } .banner.wait i { color: #c08800; }
    .banner b { font-weight: 700; }
    .form-grid-4 { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px 14px; }
    .form-grid-4 select, .form-grid-4 input { width: 100%; }
    tr.row-link { cursor: pointer; }
    td.chev { width: 24px; color: #b5b5b5; text-align: right; }

    /* Integration detail (legacy list / detail-menu / content) */
    .detail { display: flex; flex: 1; min-width: 0; }
    .d-list { width: 188px; flex-shrink: 0; border-right: 1px solid var(--line); background: #fff;
      position: sticky; top: var(--topbar-h); height: calc(100vh - var(--topbar-h)); overflow-y: auto; }
    .d-list-head { padding: 12px 14px 8px; border-bottom: 1px solid var(--line); }
    .d-list-head h3 { font-size: .88rem; margin-top: 4px; }
    .d-item { display: flex; align-items: center; gap: 8px; padding: 7px 14px; color: var(--text); font-size: .84rem;
      border-bottom: 1px solid var(--line-soft); }
    .d-item:hover { background: var(--hover); text-decoration: none; }
    .d-item.active { background: var(--active-bg); color: var(--active-text); font-weight: 600; }
    .d-item span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .d-menu { width: 150px; flex-shrink: 0; border-right: 1px solid var(--line); background: #fff;
      position: sticky; top: var(--topbar-h); height: calc(100vh - var(--topbar-h)); }
    .d-menu-head { padding: 12px 12px 8px; border-bottom: 1px solid var(--line); }
    .d-menu-head b { display: block; color: var(--ink); font-size: .86rem; overflow-wrap: anywhere; }
    .d-tab { display: flex; align-items: center; gap: 8px; padding: 7px 12px; font-size: .84rem; color: var(--text); border-left: 3px solid transparent; }
    .d-tab i { color: #777; }
    .d-tab:hover { background: var(--hover); text-decoration: none; }
    .d-tab.active { background: var(--active-bg); color: var(--active-text); border-left-color: var(--active-text); font-weight: 600; }
    .d-tab.active i { color: var(--active-text); }
    .d-content { flex: 1; min-width: 0; }
    .d-title { padding: 12px 20px; border-bottom: 1px solid var(--line); display: flex; justify-content: space-between; align-items: flex-end; gap: 12px; flex-wrap: wrap; }
    .crumb { font-size: .76rem; color: var(--muted); }
    .d-title h1 { display: flex; align-items: center; gap: 10px; font-size: 1.35rem; flex-wrap: wrap; }
    .d-body { padding: 16px 20px 40px; }
    .d-body h2 { margin-bottom: 8px; }
    .d-section { margin-top: 20px; }
    .checks .check-row { display: flex; align-items: center; gap: 10px; padding: 7px 0; border-bottom: 1px solid var(--line-soft); }
    .checks .check-row i { font-size: 1rem; }
    .checks .check-row .c-label { flex: 1; color: var(--ink); }
    .checks .check-row .c-value { color: var(--muted); font-size: .82rem; text-align: right; overflow-wrap: anywhere; }
    .ok { color: var(--green-bar); } .bad { color: var(--red); } .warn { color: #e0a100; }
    .codebox { position: relative; background: #f6f6f6; border: 1px solid var(--line); border-radius: 6px; }
    .codebox textarea { width: 100%; border: 0; background: transparent; font-family: var(--mono); font-size: .76rem;
      padding: 12px 14px; resize: vertical; color: #333; }
    .codebox .btn { position: absolute; top: 8px; right: 8px; }

    /* ── Setup / public shell ────────────────────────── */
    .setup-main { max-width: 600px; margin: 0 auto; padding: calc(var(--topbar-h) + 32px) 16px 48px; }
    .setup-main h1 { margin: 6px 0 14px; }
    .setup-main .card { padding: 20px 22px; }
    .setup-main .card p:first-child { margin-top: 0; }
    .setup-main .btn { margin-top: 10px; }
    .docs-list { padding-left: 1.2rem; line-height: 1.8; }
    ol { padding-left: 1.2rem; line-height: 1.7; }
    .org-dropdown { border: 1px solid var(--line); border-radius: 6px; padding: .5rem .9rem; margin: 1rem 0; }
    .org-dropdown summary { cursor: pointer; font-weight: 600; color: var(--ink); }
    .org-dropdown li { padding: .3rem 0; }
    .wizard { display: flex; align-items: center; margin-bottom: 18px; }
    .wizard-step { display: flex; align-items: center; gap: 8px; color: #aaa; }
    .wizard-step .dot { width: 24px; height: 24px; border-radius: 50%; border: 1.5px solid #cfcfcf; background: #fff;
      display: flex; align-items: center; justify-content: center; font-weight: 700; font-size: .76rem; color: #999; }
    .wizard-step .label { font-weight: 600; font-size: .86rem; white-space: nowrap; }
    .wizard-step.done, .wizard-step.active { color: var(--ink); }
    .wizard-step.done .dot { background: var(--ink); border-color: var(--ink); color: #fff; }
    .wizard-step.active .dot { background: var(--accent); border-color: var(--accent); color: #1d1d1d; }
    .wizard-line { flex: 1; height: 1.5px; background: #ddd; margin: 0 10px; min-width: 20px; }
    .wizard-line.done { background: var(--ink); }
    .perm { display: inline-block; font-size: .68rem; font-weight: 700; letter-spacing: .04em; text-transform: uppercase;
      background: #eeeeee; color: #555; border-radius: 3px; padding: 3px 8px; margin: 0 4px 4px 0; }

    /* ── Landing ─────────────────────────────────────── */
    .hero { background: #1f1f1f; color: #e8e8e8; }
    .wrap { max-width: 1040px; margin: 0 auto; padding: 0 24px; }
    .l-nav { display: flex; align-items: center; gap: 22px; height: 64px; }
    .l-nav .brand { font-size: 1.15rem; }
    .l-nav a.navlink { color: #cfcfcf; font-size: .86rem; }
    .l-nav .btn-signin { margin-left: auto; border: 1px solid var(--accent); color: #fff; background: transparent; }
    .l-nav .btn-signin:hover { background: rgba(255,196,81,.12); }
    .hero-grid { display: grid; grid-template-columns: minmax(0, 1.15fr) minmax(0, 1fr); gap: 48px; align-items: center; padding: 56px 0 72px; }
    .kicker { color: var(--accent); font-size: .72rem; font-weight: 700; letter-spacing: .12em; text-transform: uppercase; }
    .hero h1 { color: #fff; font-size: 2.9rem; font-weight: 800; line-height: 1.08; margin: 12px 0 18px; }
    .hero h1 em { font-style: normal; color: var(--accent); }
    .hero p.lead { color: #bdbdbd; font-size: 1.02rem; max-width: 470px; margin: 0 0 24px; }
    .hero .btn-dark { background: transparent; border: 1px solid #666; color: #fff; }
    .hero .btn-dark:hover { background: rgba(255,255,255,.06); }
    .logpanel { background: #161616; border: 1px solid #343434; border-radius: 8px; font-family: var(--mono); font-size: .76rem; }
    .logpanel-head { display: flex; justify-content: space-between; align-items: center; padding: 9px 12px; border-bottom: 1px solid #2e2e2e; color: #aaa; }
    .logpanel-body { padding: 8px 12px 12px; }
    .logline { display: flex; gap: 10px; padding: 3px 0; white-space: nowrap; overflow: hidden; }
    .logline .t { color: #777; } .logline .k { color: var(--accent); } .logline .k.ok { color: #6cc57d; }
    .logline .v { color: #e0e0e0; overflow: hidden; text-overflow: ellipsis; }
    .how { padding: 56px 0; }
    .how h2 { font-size: 1.7rem; margin: 6px 0 24px; }
    .steps { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 16px; }
    .step { border: 1px solid var(--line); border-radius: 6px; padding: 18px; }
    .step-num { font-family: var(--heading-font); color: var(--accent); font-weight: 800; font-size: 1.3rem; display: flex; align-items: center; gap: 8px; }
    .step-num i { color: var(--ink); font-size: 1rem; }
    .step h3 { margin: 10px 0 6px; }
    .step p { margin: 0; color: var(--muted); font-size: .86rem; }
    .l-foot { border-top: 1px solid var(--line); padding: 14px 0; font-size: .8rem; color: var(--muted); }
    .l-foot .wrap { display: flex; justify-content: space-between; }

    @media (max-width: 1000px) {
      .tiles { grid-template-columns: repeat(2, minmax(0, 1fr)); }
      .grid-2, .hero-grid, .steps { grid-template-columns: minmax(0, 1fr); }
      .form-grid-4 { grid-template-columns: repeat(2, minmax(0, 1fr)); }
      .ess { --cols: 2 !important; }
      .d-list { width: 150px; }
      .d-menu { width: 128px; }
      .top-search { display: none; }
    }
    @media (max-width: 720px) {
      .sidebar { width: 52px; } .side-link span, .side-label { display: none; }
      .d-list { display: none; }
      .form-grid, .form-grid-4 { grid-template-columns: minmax(0, 1fr); }
      .org-chip { display: none; }
    }
  </style>"""


def _parse_ts(ts: str):
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _ago(ts: str, short: bool = False) -> str:
    dt = _parse_ts(ts)
    if dt is None:
        return "—"
    secs = int((datetime.now(timezone.utc) - dt).total_seconds())
    if secs < 60:
        return "now" if short else "just now"
    mins, hours, days = secs // 60, secs // 3600, secs // 86400
    if short:
        return f"{mins}m" if mins < 60 else f"{hours}h" if hours < 24 else f"{days}d"
    if mins < 60:
        return f"{mins} min ago"
    if hours < 24:
        return f"{hours} hour{'s' if hours != 1 else ''} ago"
    return f"{days} day{'s' if days != 1 else ''} ago"


def _when(ts: str) -> str:
    """Relative time with the exact timestamp as a hover title."""
    return f'<span title="{html.escape(ts or "")}">{_ago(ts)}</span>'


def _phase_pill(phase: str) -> str:
    cls = "pill-green" if phase == "Ready" else "pill-red" if phase == "Failed" else "pill-amber"
    return f'<span class="pill {cls}">{html.escape(phase or "Pending")}</span>'


def _phase_dot(phase: str) -> str:
    cls = "green" if phase == "Ready" else "red" if phase == "Failed" else "amber"
    return f'<span class="dot {cls}"></span>'


def _outcome_pill(outcome: str) -> str:
    cls = {"succeeded": "pill-green", "failed": "pill-red"}.get(outcome, "pill-amber")
    return f'<span class="pill {cls}">{html.escape(outcome)}</span>'


def _ci_repo_label(ci: dict) -> str:
    org = ci.get("repoOrg", "")
    if ci.get("repoName"):
        return f"{org}/{ci['repoName']}"
    if ci.get("repoNames"):
        return f"{org}/{{{', '.join(ci['repoNames'])}}}"
    return f"{org}/*"


def _account_url(ci_ns: str, ci_name: str, tab: str = "") -> str:
    url = f"/manage/accounts?ns={urllib.parse.quote(ci_ns)}&name={urllib.parse.quote(ci_name)}"
    return url + (f"&tab={tab}" if tab else "")


def _flash_html(flash: str) -> str:
    return f'<div class="flash"><i class="bi bi-info-circle"></i><div>{html.escape(flash)}</div></div>' if flash else ""


def app_installed_on(org: str):
    """True/False whether this App has an installation on `org` (GET /orgs/{org}/installation
    with the App JWT - 404 means not installed), None when it can't be determined (App not
    configured yet, GitHub unreachable). Never raises - this only feeds status displays."""
    if not github_app_configured():
        return None
    try:
        req = urllib.request.Request(
            f"https://api.github.com/orgs/{org}/installation",
            headers={"Authorization": f"Bearer {app_jwt()}", "Accept": "application/vnd.github+json"},
        )
        with urllib.request.urlopen(req, timeout=5):
            return True
    except urllib.error.HTTPError as e:
        return False if e.code == 404 else None
    except Exception:  # noqa: BLE001 - status display only, see docstring
        return None


def _initials(identity: str) -> str:
    local = identity.split("@", 1)[0]
    parts = [p for p in re.split(r"[._\-]+", local) if p]
    if len(parts) >= 2:
        return (parts[0][0] + parts[1][0]).upper()
    return (local[:2] or "?").upper()


# ── Package discovery ───────────────────────────────────────
# Two sides, matched by (type, name): what is PUBLISHED in the Forgejo package registry
# (helm / container / pypi) and what the repos DEFINE in source (Chart.yaml, Dockerfile,
# pyproject.toml / setup.py). The published side needs a Forgejo token only for private
# packages; the source side needs the GitHub App's `contents: read` permission and fails closed
# (with a visible banner) until an org admin approves it. The scan runs in a background thread
# and is cached, so the page never blocks on hundreds of GitHub calls.
FORGEJO_API_URL = os.environ.get("FORGEJO_API_URL", HOMEPAGE_URL).rstrip("/")
FORGEJO_PACKAGES_OWNER = os.environ.get("FORGEJO_PACKAGES_OWNER", OWNER_ORG)
FORGEJO_PACKAGES_TOKEN_FILE = os.environ.get("FORGEJO_PACKAGES_TOKEN_FILE", "")
PACKAGE_TYPES = {"helm": "Helm charts", "container": "Container images", "pypi": "Python packages"}
PACKAGE_SCAN_TTL_SECONDS = 900
PACKAGE_MAX_FILES_PER_REPO = 30
_SOURCE_SKIP_DIRS = {"node_modules", "vendor", ".git", "tests", "test", "examples", "example", "testdata", ".venv", "venv"}
_package_scan = {"at": 0.0, "running": False, "data": None, "started": 0.0, "done": 0, "total": 0}
_package_scan_lock = threading.Lock()


def _forgejo_packages_token() -> str:
    try:
        return open(FORGEJO_PACKAGES_TOKEN_FILE).read().strip() if FORGEJO_PACKAGES_TOKEN_FILE else ""
    except OSError:
        return ""


def _get_json(url: str, headers: dict, timeout: int = 15):
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read())


def fetch_published_packages() -> tuple:
    """(packages, error). Newest created_at per (type, name) is 'latest'."""
    headers = {"Accept": "application/json"}
    token = _forgejo_packages_token()
    if token:
        headers["Authorization"] = f"token {token}"
    grouped, error = {}, ""
    for ptype in PACKAGE_TYPES:
        page = 1
        try:
            while True:
                batch = _get_json(
                    f"{FORGEJO_API_URL}/api/v1/packages/{urllib.parse.quote(FORGEJO_PACKAGES_OWNER)}"
                    f"?type={ptype}&limit=50&page={page}", headers)
                for p in batch:
                    key = (ptype, p["name"].lower())
                    g = grouped.setdefault(key, {"type": ptype, "name": p["name"], "versions": 0, "latest": "",
                                                 "updated": "", "repo": ""})
                    g["versions"] += 1
                    if p.get("created_at", "") >= g["updated"]:
                        g["latest"], g["updated"] = p.get("version", ""), p.get("created_at", "")
                    g["repo"] = g["repo"] or (p.get("repository") or {}).get("full_name", "")
                if len(batch) < 50:
                    break
                page += 1
        except Exception as e:  # noqa: BLE001 - one type failing must not hide the others
            error = f"Forgejo packages ({ptype}): {e}" + ("" if token else " - no token configured, only public packages are visible")
    return list(grouped.values()), error


def _strip_quotes(value: str) -> str:
    return value.strip().strip("'\"")


def parse_source_file(kind: str, repo: str, path: str, text: str) -> dict:
    """One source package from a Chart.yaml / Dockerfile / pyproject.toml / setup.py, or None."""
    if kind == "helm":
        name = re.search(r"^name:\s*(\S+)", text, re.M)
        version = re.search(r"^version:\s*(\S+)", text, re.M)
        return {"type": "helm", "name": _strip_quotes(name.group(1)) if name else "", "version": _strip_quotes(version.group(1)) if version else "",
                "detail": ""} if name else None
    if kind == "pypi":
        name = version = ""
        try:
            import tomllib  # Python 3.11+
            data = tomllib.loads(text) if path.endswith(".toml") else {}
            proj = data.get("project") or (data.get("tool") or {}).get("poetry") or {}
            name, version = proj.get("name", ""), str(proj.get("version", "") or "")
        except Exception:  # noqa: BLE001 - unparseable file just yields no package
            pass
        if not name and path.endswith("setup.py"):
            m = re.search(r"name\s*=\s*['\"]([^'\"]+)['\"]", text)
            v = re.search(r"version\s*=\s*['\"]([^'\"]+)['\"]", text)
            name, version = (m.group(1) if m else ""), (v.group(1) if v else "")
        return {"type": "pypi", "name": name, "version": version, "detail": ""} if name else None
    if kind == "container":
        froms = re.findall(r"^FROM\s+(\S+)", text, re.M | re.I)
        directory = path.rsplit("/", 1)[0] if "/" in path else ""
        name = (directory.rsplit("/", 1)[-1] if directory else repo.split("/", 1)[-1]).lower()
        return {"type": "container", "name": name, "version": "", "detail": f"base {froms[-1]}" if froms else ""}
    return None


def _source_kind(path: str) -> str:
    base = path.rsplit("/", 1)[-1]
    if base == "Chart.yaml":
        return "helm"
    if base in ("pyproject.toml", "setup.py"):
        return "pypi"
    if base == "Dockerfile" or base.startswith("Dockerfile.") or base.endswith(".Dockerfile"):
        return "container"
    return ""


def scan_repo_sources(org: str, repo: str, token: str) -> list:
    """Source packages of one repo; raises on the first GitHub error so the caller can tell
    'App lacks contents: read' apart from 'repo has no packages'."""
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
    tree = _get_json(f"https://api.github.com/repos/{org}/{repo}/git/trees/HEAD?recursive=1", headers)
    wanted = []
    for node in tree.get("tree", []):
        if node.get("type") != "blob":
            continue
        parts = node["path"].split("/")
        if any(p in _SOURCE_SKIP_DIRS for p in parts[:-1]) or "charts" in parts[:-1] and parts[-1] == "Chart.yaml" and parts.count("charts") > 1:
            continue
        kind = _source_kind(node["path"])
        if kind:
            wanted.append((kind, node["path"]))
    found = []
    raw_headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github.raw+json"}
    for kind, path in wanted[:PACKAGE_MAX_FILES_PER_REPO]:
        req = urllib.request.Request(
            f"https://api.github.com/repos/{org}/{repo}/contents/{urllib.parse.quote(path)}", headers=raw_headers)
        with urllib.request.urlopen(req, timeout=15) as resp:
            text = resp.read(200_000).decode("utf-8", errors="replace")
        pkg = parse_source_file(kind, f"{org}/{repo}", path, text)
        if pkg:
            pkg.update(repo=f"{org}/{repo}", path=path)
            found.append(pkg)
    return found


def fetch_source_packages(progress) -> tuple:
    """(packages, repos_scanned, error)."""
    packages, scanned, error = [], 0, ""
    if not github_app_configured():
        return [], 0, "GitHub App is not configured yet"
    for org in sorted(ALLOWED_ORGS):
        try:
            token = installation_token(org)
            repos = list_installation_repos(org)
        except Exception as e:  # noqa: BLE001
            error = f"{org}: {e}"
            continue
        progress(total_add=len(repos))

        def one(repo, org=org, token=token):
            try:
                return scan_repo_sources(org, repo, token), None
            except urllib.error.HTTPError as e:
                return [], e.code
            except Exception as e:  # noqa: BLE001
                return [], str(e)
            finally:
                progress(done_add=1)
        with ThreadPoolExecutor(max_workers=8) as pool:
            for found, err in pool.map(one, repos):
                packages += found
                scanned += 1
                if err in (403, 404) and not error:
                    error = ("GitHub App can't read repository contents (HTTP %s). Approve the `contents: read` permission "
                             "on the App's installation, then scan again." % err)
    return packages, scanned, error


def build_package_catalog(published: list, source: list) -> list:
    """Match the two sides by (type, name); a container's source name also matches the repo name."""
    rows = {}
    for p in published:
        rows[(p["type"], p["name"].lower().rsplit("/", 1)[-1])] = {
            "type": p["type"], "name": p["name"], "repo": p["repo"], "path": "", "source_version": "", "detail": "",
            "published_version": p["latest"], "versions": p["versions"], "updated": p["updated"], "published": True, "source": False}
    for s in source:
        key = (s["type"], s["name"].lower())
        if key not in rows and s["type"] == "container":
            alt = (s["type"], s["repo"].split("/", 1)[-1].lower())
            key = alt if alt in rows else key
        row = rows.setdefault(key, {"type": s["type"], "name": s["name"], "repo": s["repo"], "path": "", "source_version": "",
                                    "detail": "", "published_version": "", "versions": 0, "updated": "", "published": False, "source": False})
        row.update(source=True, path=s["path"], source_version=s["version"], detail=s["detail"], repo=row["repo"] or s["repo"])
    for row in rows.values():
        if row["published"] and row["source"]:
            ahead = row["source_version"] and row["published_version"] and row["source_version"] != row["published_version"] \
                and row["type"] != "container"
            row["status"] = "source-ahead" if ahead else "in-sync"
        else:
            row["status"] = "registry-only" if row["published"] else "source-only"
    return sorted(rows.values(), key=lambda r: (r["type"], r["name"].lower()))


# ── Package detail: Dockerfile structure, Helm chart, Python project ─────────
# Read live from the repo on demand (not stored by the scan), so a detail page always shows the
# file as it is now. Stdlib only: a purpose-built reader for the Chart.yaml / Chart.lock shape
# instead of a YAML dependency, tomllib for pyproject.toml.
DOCKER_LAYER_INSTRUCTIONS = {"RUN", "COPY", "ADD"}


def github_file_text(org: str, repo: str, path: str) -> str:
    """Text of one file in a repo, or '' when it doesn't exist. Raises on other errors."""
    token = installation_token(org)
    req = urllib.request.Request(
        f"https://api.github.com/repos/{org}/{repo}/contents/{urllib.parse.quote(path)}",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github.raw+json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.read(400_000).decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return ""
        raise


def parse_dockerfile(text: str) -> dict:
    """Stages with their instructions. RUN/COPY/ADD each create a filesystem layer; everything
    else is metadata. `copies_from` records COPY --from=<stage|image> edges between stages."""
    logical, buf = [], ""
    for raw in text.splitlines():
        s = raw.strip()
        if s.startswith("#"):
            continue
        if not s and not buf:
            continue
        if s.endswith("\\"):
            buf += s[:-1] + " "
            continue
        logical.append((buf + s).strip())
        buf = ""
    if buf.strip():
        logical.append(buf.strip())
    stages, global_args = [], []
    for line in logical:
        inst, _, args = line.partition(" ")
        inst, args = inst.upper(), args.strip()
        if inst == "FROM":
            m = re.match(r"(?:--platform=\S+\s+)?(\S+)(?:\s+AS\s+(\S+))?", args, re.I)
            stages.append({"index": len(stages), "base": m.group(1) if m else args, "name": (m.group(2) or "") if m else "",
                           "steps": [], "copies_from": []})
        elif stages:
            stages[-1]["steps"].append({"inst": inst, "args": args, "layer": inst in DOCKER_LAYER_INSTRUCTIONS})
            if inst == "COPY":
                m = re.search(r"--from=(\S+)", args)
                if m:
                    stages[-1]["copies_from"].append(m.group(1))
        elif inst == "ARG":
            global_args.append(args)
    final = stages[-1] if stages else None
    meta = {}
    if final:
        for step in final["steps"]:
            if step["inst"] in ("EXPOSE", "USER", "WORKDIR", "ENTRYPOINT", "CMD", "HEALTHCHECK", "VOLUME"):
                meta[step["inst"].lower()] = step["args"]
    warnings = []
    if final and "user" not in meta:
        warnings.append("No USER instruction in the final stage: the container runs as root.")
    for st in stages:
        base = st["base"]
        if base != "scratch" and not any(base == s["name"] for s in stages) and (":" not in base.split("/")[-1] or base.endswith(":latest")):
            warnings.append(f"Stage {st['index'] + 1} base `{base}` has no pinned tag.")
        for step in st["steps"]:
            if step["inst"] == "ADD" and re.search(r"https?://", step["args"]):
                warnings.append("ADD from a URL: prefer RUN curl with a checksum.")
    layers = sum(1 for st in stages for step in st["steps"] if step["layer"])
    final_layers = sum(1 for step in (final["steps"] if final else []) if step["layer"])
    return {"stages": stages, "global_args": global_args, "meta": meta, "warnings": warnings,
            "layers_total": layers, "layers_final": final_layers}


def parse_simple_yaml_list(text: str) -> tuple:
    """(top-level scalars, {section: [list items]}) for the Chart.yaml / Chart.lock shape: scalar
    keys, plus sections that are lists of scalars or lists of one-level mappings
    (dependencies, maintainers, ...). Not a general YAML parser."""
    scalars, sections, key, cur = {}, {}, None, None
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line[0] not in " \t-":
            name, _, val = line.partition(":")
            name, val = name.strip(), re.split(r"\s+#", val.strip())[0].strip()
            if val == "":
                key, cur = name, None
                sections[key] = []
            else:
                key, cur = None, None
                scalars[name] = _strip_quotes(val)
            continue
        if key is None:
            continue
        s = line.strip()
        if s.startswith("- "):
            s = s[2:].strip()
            if re.match(r"^[A-Za-z0-9_.-]+:\s", s + " ") and ":" in s:
                cur = {}
                sections[key].append(cur)
                k, _, v = s.partition(":")
                cur[k.strip()] = _strip_quotes(re.split(r"\s+#", v.strip())[0])
            else:
                cur = None
                sections[key].append(_strip_quotes(s))
        elif cur is not None and ":" in s:
            k, _, v = s.partition(":")
            cur[k.strip()] = _strip_quotes(re.split(r"\s+#", v.strip())[0])
    return scalars, sections


def parse_helm_chart(chart_text: str, lock_text: str, values_text: str) -> dict:
    meta, sections = parse_simple_yaml_list(chart_text)
    deps = [d for d in sections.get("dependencies", []) if isinstance(d, dict)]
    _lock_meta, lock_sections = parse_simple_yaml_list(lock_text) if lock_text else ({}, {})
    resolved = {d.get("name"): d.get("version", "") for d in lock_sections.get("dependencies", []) if isinstance(d, dict)}
    for d in deps:
        d["resolved"] = resolved.get(d.get("alias") or d.get("name")) or resolved.get(d.get("name"), "")
    top_keys = []
    for line in values_text.splitlines():
        m = re.match(r"^([A-Za-z0-9_.-]+):\s*(.*)$", line)
        if m and not line.startswith("#"):
            val = re.split(r"\s+#", m.group(2))[0].strip()
            top_keys.append((m.group(1), val if val and not val.startswith(("|", ">")) else ""))
    return {"meta": meta, "maintainers": [m for m in sections.get("maintainers", []) if isinstance(m, dict)],
            "keywords": [k for k in sections.get("keywords", []) if isinstance(k, str)],
            "deps": deps, "has_lock": bool(lock_text), "values": values_text, "values_keys": top_keys}


def parse_pep508(spec: str) -> dict:
    marker = ""
    if ";" in spec:
        spec, marker = spec.split(";", 1)
    m = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(\[[^\]]*\])?\s*(.*)$", spec)
    return {"name": m.group(1), "extras": (m.group(2) or "").strip("[]"), "spec": m.group(3).strip().strip("()"),
            "marker": marker.strip()} if m else {"name": spec.strip(), "extras": "", "spec": "", "marker": marker.strip()}


def parse_python_project(text: str, path: str) -> dict:
    out = {"name": "", "version": "", "description": "", "requires_python": "", "license": "", "authors": [], "deps": [],
           "optional": {}, "scripts": {}, "backend": "", "build_requires": [], "urls": {}, "classifiers": 0, "format": "pyproject.toml"}
    if path.endswith("setup.py"):
        out["format"] = "setup.py"
        for field, rx in (("name", r"name\s*=\s*['\"]([^'\"]+)"), ("version", r"version\s*=\s*['\"]([^'\"]+)"),
                          ("description", r"description\s*=\s*['\"]([^'\"]+)"), ("requires_python", r"python_requires\s*=\s*['\"]([^'\"]+)")):
            m = re.search(rx, text)
            out[field] = m.group(1) if m else ""
        m = re.search(r"install_requires\s*=\s*\[(.*?)\]", text, re.S)
        if m:
            out["deps"] = [parse_pep508(x) for x in re.findall(r"['\"]([^'\"]+)['\"]", m.group(1))]
        return out
    import tomllib
    data = tomllib.loads(text)
    proj = data.get("project") or {}
    poetry = (data.get("tool") or {}).get("poetry") or {}
    src = proj or poetry
    out.update(name=src.get("name", ""), version=str(src.get("version", "") or ""), description=src.get("description", "") or "",
               requires_python=proj.get("requires-python", "") or (poetry.get("dependencies") or {}).get("python", "") or "")
    lic = proj.get("license")
    out["license"] = lic if isinstance(lic, str) else (lic or {}).get("text", "") if isinstance(lic, dict) else ""
    out["authors"] = [a.get("name", "") if isinstance(a, dict) else str(a) for a in (proj.get("authors") or poetry.get("authors") or [])]
    out["deps"] = [parse_pep508(d) for d in proj.get("dependencies", [])] or [
        {"name": k, "extras": "", "spec": v if isinstance(v, str) else str(v.get("version", "")), "marker": ""}
        for k, v in (poetry.get("dependencies") or {}).items() if k.lower() != "python"]
    out["optional"] = {g: [parse_pep508(d) for d in ds] for g, ds in (proj.get("optional-dependencies") or {}).items()}
    out["scripts"] = dict(proj.get("scripts") or poetry.get("scripts") or {})
    build = data.get("build-system") or {}
    out["backend"] = build.get("build-backend", "")
    out["build_requires"] = list(build.get("requires", []))
    out["urls"] = dict(proj.get("urls") or {})
    out["classifiers"] = len(proj.get("classifiers") or [])
    return out


def parse_wheel_filename(filename: str) -> dict:
    """PEP 427: {dist}-{version}[-{build}]-{python}-{abi}-{platform}.whl, or an sdist."""
    if filename.endswith(".whl"):
        parts = filename[:-4].split("-")
        if len(parts) >= 5:
            py, abi, plat = parts[-3], parts[-2], parts[-1]
            return {"kind": "wheel", "python": py, "abi": abi, "platform": plat,
                    "pure": abi == "none" and plat == "any"}
    return {"kind": "sdist" if filename.endswith((".tar.gz", ".zip")) else "file"}


def fetch_package_files(ptype: str, name: str, version: str) -> tuple:
    """(files, error): the uploaded files of one published package version."""
    headers = {"Accept": "application/json"}
    token = _forgejo_packages_token()
    if token:
        headers["Authorization"] = f"token {token}"
    try:
        files = _get_json(f"{FORGEJO_API_URL}/api/v1/packages/{urllib.parse.quote(FORGEJO_PACKAGES_OWNER)}/{ptype}/"
                          f"{urllib.parse.quote(name, safe='')}/{urllib.parse.quote(version, safe='')}/files", headers)
        return files, ""
    except Exception as e:  # noqa: BLE001 - the detail page still renders without it
        return [], str(e)


def _svg_esc(text: str, limit: int = 34) -> str:
    text = text if len(text) <= limit else text[:limit - 1] + "…"
    return html.escape(text)


def dependency_diagram_svg(title: str, subtitle: str, deps: list) -> str:
    """deps: [(name, detail, tag)] - the package on the left, one box per dependency on the right,
    an arrow for each labelled with the version constraint."""
    row_h, top = 54, 14
    height = max(100, top * 2 + row_h * max(len(deps), 1))
    cy = height // 2
    parts = [f'<svg viewBox="0 0 700 {height}" role="img" aria-label="Dependency diagram for {html.escape(title)}" '
             f'style="width:100%;max-width:700px;height:auto;color:var(--ink);font-family:var(--font);">'
             '<defs><marker id="dep-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto">'
             '<path d="M0 0L10 5L0 10z" fill="currentColor"/></marker></defs>',
             f'<rect x="10" y="{cy - 28}" width="190" height="56" rx="6" fill="var(--amber-bg)" stroke="currentColor"/>'
             f'<text x="105" y="{cy - 4}" text-anchor="middle" font-size="13" font-weight="700" fill="currentColor">{_svg_esc(title, 24)}</text>'
             f'<text x="105" y="{cy + 14}" text-anchor="middle" font-size="11" fill="currentColor">{_svg_esc(subtitle, 26)}</text>']
    for i, (name, detail, tag) in enumerate(deps):
        y = top + i * row_h + row_h // 2
        parts.append(f'<path d="M200 {cy} C 280 {cy}, 300 {y}, 380 {y}" fill="none" stroke="currentColor" stroke-width="1.4" marker-end="url(#dep-arrow)"/>')
        if tag:
            parts.append(f'<text x="290" y="{(cy + y) // 2 - 4}" text-anchor="middle" font-size="10" fill="currentColor">{_svg_esc(tag, 18)}</text>')
        parts.append(f'<rect x="382" y="{y - 22}" width="300" height="44" rx="6" fill="var(--surface)" stroke="currentColor"/>'
                     f'<text x="394" y="{y - 3}" font-size="12.5" font-weight="700" fill="currentColor">{_svg_esc(name, 36)}</text>'
                     f'<text x="394" y="{y + 13}" font-size="10.5" fill="currentColor">{_svg_esc(detail, 44)}</text>')
    if not deps:
        parts.append(f'<text x="390" y="{cy + 4}" font-size="12" fill="currentColor">no dependencies</text>')
    parts.append("</svg>")
    return "".join(parts)


def dockerfile_diagram_svg(stages: list) -> str:
    """Stages stacked top to bottom, each with its base image on the left; COPY --from edges
    between stages run along the right-hand side."""
    row_h = 74
    height = max(90, 20 + row_h * len(stages))
    right = 560
    ys = {}
    parts = [f'<svg viewBox="0 0 700 {height}" role="img" aria-label="Dockerfile build stages" '
             f'style="width:100%;max-width:700px;height:auto;color:var(--ink);font-family:var(--font);">'
             '<defs><marker id="df-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto">'
             '<path d="M0 0L10 5L0 10z" fill="currentColor"/></marker></defs>']
    for st in stages:
        y = 14 + st["index"] * row_h
        ys[st["name"] or str(st["index"])] = y + 28
        ys[str(st["index"])] = y + 28
        layers = sum(1 for s in st["steps"] if s["layer"])
        last = st["index"] == len(stages) - 1
        parts.append(f'<rect x="10" y="{y}" width="190" height="56" rx="6" fill="var(--surface)" stroke="currentColor" stroke-dasharray="4 3"/>'
                     f'<text x="22" y="{y + 24}" font-size="12" font-weight="700" fill="currentColor">{_svg_esc(st["base"], 24)}</text>'
                     f'<text x="22" y="{y + 42}" font-size="10.5" fill="currentColor">base image</text>'
                     f'<path d="M200 {y + 28} L 300 {y + 28}" stroke="currentColor" stroke-width="1.4" marker-end="url(#df-arrow)"/>'
                     f'<rect x="302" y="{y}" width="{right - 302 - 40}" height="56" rx="6" fill="{"var(--amber-bg)" if last else "var(--surface)"}" stroke="currentColor"/>'
                     f'<text x="314" y="{y + 24}" font-size="13" font-weight="700" fill="currentColor">stage {st["index"] + 1}{" · " + _svg_esc(st["name"], 18) if st["name"] else ""}{" (final image)" if last else ""}</text>'
                     f'<text x="314" y="{y + 42}" font-size="11" fill="currentColor">{layers} layer{"s" if layers != 1 else ""} · {len(st["steps"])} instructions</text>')
    for st in stages:
        for src in st["copies_from"]:
            if src in ys:
                y1, y2 = ys[src], 14 + st["index"] * row_h + 28
                x = right - 20
                parts.append(f'<path d="M{x - 20} {y1 + 14} L {x + 24} {y1 + 14} L {x + 24} {y2 - 14} L {x - 20} {y2 - 14}" fill="none" stroke="currentColor" '
                             f'stroke-width="1.2" stroke-dasharray="5 3" marker-end="url(#df-arrow)"/>'
                             f'<text x="{x + 30}" y="{(y1 + y2) // 2}" font-size="10" fill="currentColor">COPY --from</text>')
    parts.append("</svg>")
    return "".join(parts)


def _run_package_scan():
    def progress(total_add=0, done_add=0):
        with _package_scan_lock:
            _package_scan["total"] += total_add
            _package_scan["done"] += done_add
    try:
        published, pub_error = fetch_published_packages()
        source, scanned, src_error = fetch_source_packages(progress)
        data = {"rows": build_package_catalog(published, source), "published_error": pub_error, "source_error": src_error,
                "repos_scanned": scanned, "finished": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    except Exception as e:  # noqa: BLE001 - the thread must always finish
        print(f"package scan failed: {e}", flush=True)
        data = {"rows": [], "published_error": f"scan failed: {e}", "source_error": "", "repos_scanned": 0,
                "finished": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    with _package_scan_lock:
        _package_scan.update(data=data, at=time.time(), running=False)


def ensure_package_scan(force: bool = False) -> None:
    """Start a background scan when the cache is empty or stale (or forced) and none is running."""
    with _package_scan_lock:
        stale = _package_scan["data"] is None or time.time() - _package_scan["at"] > PACKAGE_SCAN_TTL_SECONDS
        if _package_scan["running"] or not (stale or force):
            return
        _package_scan.update(running=True, started=time.time(), done=0, total=0)
    threading.Thread(target=_run_package_scan, daemon=True).start()


_NAV = [
    ("dashboard", "/manage", "Dashboard", "bi-grid-1x2"),
    ("overview", "/manage/overview", "Overview", "bi-speedometer2"),
    ("integrations", "/manage/integrations", "Integrations", "bi-diagram-3"),
    ("packages", "/manage/packages", "Packages", "bi-box-seam"),
    ("reprovision", "/manage/reprovision", "Re-provision", "bi-arrow-repeat"),
    ("activity", "/manage/activity", "Activity", "bi-clock-history"),
    ("webhooks", "/manage/webhooks", "Webhook deliveries", "bi-broadcast"),
]
_NAV_SETTINGS = [
    ("managers", "/manage/managers", "Managers", "bi-people"),
    ("audit", "/manage/audit", "Audit log", "bi-journal-text"),
    ("configuration", "/manage/configuration", "Configuration", "bi-sliders"),
]
_MANAGE_ROUTES = {href: key for key, href, _label, _icon in _NAV + _NAV_SETTINGS}


def _attention_items(cis: list) -> list:
    """What needs a human: failed or pending integrations, pending deletions, and orgs the
    App isn't installed on. Shared by the dashboard's "Needs attention" card and the
    notifications bell, so both always agree."""
    items = []
    for ci in sorted(cis, key=lambda c: c["name"]):
        if ci.get("deleteRequested"):
            items.append({"icon": "bi-trash3 warn", "title": ci["name"], "sub": "Deletion pending - access is revoked on the next reconcile",
                          "href": _account_url(ci["namespace"], ci["name"]), "action": "View"})
        elif ci["phase"] == "Failed":
            items.append({"icon": "bi-x-circle bad", "title": ci["name"], "sub": (ci["message"] or "reconcile failed")[:140],
                          "href": _account_url(ci["namespace"], ci["name"], "diagnose"), "action": "Diagnose"})
        elif ci["phase"] != "Ready":
            items.append({"icon": "bi-hourglass-split warn", "title": ci["name"], "sub": "Pending first reconcile",
                          "href": _account_url(ci["namespace"], ci["name"]), "action": "View"})
    if not github_app_configured():
        items.append({"icon": "bi-exclamation-triangle warn", "title": "GitHub App", "sub": "Not configured yet",
                      "href": "/setup", "action": "Set up"})
    else:
        missing = [org for org in sorted(ALLOWED_ORGS) if app_installed_on(org) is False]
        org_ids = resolve_org_ids(missing) if missing else {}
        for org in missing:
            items.append({"icon": "bi-exclamation-triangle warn", "title": org, "sub": "GitHub App not installed on this org",
                          "href": install_url_for_org(org, org_ids), "action": "Install"})
    return items


def _search_items(cis: list) -> list:
    items = [{"group": "Integrations", "label": ci["name"], "sub": _ci_repo_label(ci), "icon": "bi-diagram-3",
              "href": _account_url(ci["namespace"], ci["name"])} for ci in sorted(cis, key=lambda c: c["name"])]
    items += [{"group": "Pages", "label": label, "sub": "", "icon": icon, "href": href}
              for _key, href, label, icon in _NAV + _NAV_SETTINGS]
    items += [
        {"group": "Actions", "label": "Re-provision repos", "sub": "", "icon": "bi-plus-lg", "href": "/manage/reprovision"},
        {"group": "Actions", "label": "Add manager", "sub": "", "icon": "bi-person-plus", "href": "/manage/managers#add"},
        {"group": "Actions", "label": "Export audit log (CSV)", "sub": "", "icon": "bi-download", "href": "/manage/audit.csv"},
        {"group": "Actions", "label": "GitHub App setup", "sub": "", "icon": "bi-github", "href": "/setup"},
    ]
    return items


def _topbar_html(identity: str = "", search: str = "") -> str:
    orgs = sorted(ALLOWED_ORGS)
    org_label = (orgs[0] + (f" +{len(orgs) - 1}" if len(orgs) > 1 else "")) if orgs else "no org"
    user_html = (
        f'<span class="avatar">{html.escape(_initials(identity))}</span><span>{html.escape(identity)}</span>'
        if identity else ""
    )
    return f"""
<header class="topbar">
  <a class="brand" href="/manage"><i class="bi bi-hexagon-fill"></i>{html.escape(MANIFEST_NAME)}</a>
  <span class="org-chip" title="{html.escape(', '.join(orgs))}"><i class="bi bi-building"></i>{html.escape(org_label)}</span>
  <form class="top-search" method="get" action="/manage/integrations">
    <i class="bi bi-search"></i>
    <input type="text" name="q" id="topSearch" value="{html.escape(search)}" placeholder="Search integrations, repos, pages" autocomplete="off">
    <span class="kbd">Ctrl K</span>
  </form>
  <div class="top-right">
    {'<button class="bell" type="button" id="bellBtn" title="Notifications"><i class="bi bi-bell"></i><span class="count" id="bellCount" hidden></span></button>' if identity else ''}
    {user_html}
  </div>
</header>"""


def _sidebar_html(active: str) -> str:
    def link(key, href, label, icon):
        cls = "side-link active" if key == active else "side-link"
        return f'<a class="{cls}" href="{href}"><i class="bi {icon}"></i><span>{label}</span></a>'
    return (
        '<nav class="sidebar">'
        + "".join(link(*item) for item in _NAV)
        + '<div class="side-label">Settings</div>'
        + "".join(link(*item) for item in _NAV_SETTINGS)
        + "</nav>"
    )


PWA_THEME_COLOR = "#1d1d1d"
PWA_FILES = (
    "/manifest.webmanifest",
    "/pwa-icon-192.png",
    "/pwa-icon-512.png",
    "/pwa-icon-maskable-512.png",
)
# Makes the portal installable as an app ("Add to home screen" / "Install"). No service worker
# on purpose: the pages are live, SSO-gated data, so nothing should be cached for offline use.
PWA_MANIFEST = {
    "name": MANIFEST_NAME,
    "short_name": "CI Onboarding",
    "description": "Manage CI integrations, packages and reconciler runs.",
    "start_url": "/manage",
    "scope": "/",
    "display": "standalone",
    "background_color": PWA_THEME_COLOR,
    "theme_color": PWA_THEME_COLOR,
    "icons": [
        {"src": "/pwa-icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
        {"src": "/pwa-icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
        {"src": "/pwa-icon-maskable-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
    ],
}


def _doc(title: str, body: str) -> str:
    return f"""<!doctype html>
<html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)} · {html.escape(MANIFEST_NAME)}</title>
<link rel="icon" type="image/png" href="/favicon.png">
<link rel="manifest" href="/manifest.webmanifest">
<link rel="apple-touch-icon" href="/pwa-icon-192.png">
<meta name="theme-color" content="{PWA_THEME_COLOR}">
{_PAGE_STYLE}
</head><body>
{body}
</body></html>"""


def _modal(modal_id: str, title: str, body_html: str, foot_html: str, action: str = "") -> str:
    """A native <dialog>; opened by any element with data-open="<id>", closed by data-close.
    With `action`, the whole dialog is one POST form, so its buttons submit it."""
    inner = f"""<div class="modal-head"><h3>{html.escape(title)}</h3><button class="x" type="button" data-close aria-label="Close"><i class="bi bi-x-lg"></i></button></div>
<div class="modal-body">{body_html}</div>
<div class="modal-foot">{foot_html}</div>"""
    if action:
        inner = f'<form method="post" action="{action}" style="margin:0;">{inner}</form>'
    return f'<dialog class="modal" id="{modal_id}">{inner}</dialog>'


def _confirm_field(expected: str, button_id: str) -> str:
    """Type-to-confirm: the submit button stays disabled until `expected` is typed exactly."""
    return (f'<label class="field" style="margin-top:12px;"><span>Type <b style="color:var(--ink)">{html.escape(expected)}</b> to confirm</span>'
            f'<input type="text" autocomplete="off" data-confirm="{html.escape(expected)}" data-confirm-button="{button_id}"></label>')


_SHELL_JS = """
<dialog class="modal palette" id="palette">
  <input type="text" id="palQ" placeholder="Search integrations, pages and actions" autocomplete="off">
  <div class="pal-list" id="palList"></div>
</dialog>
<div class="notif" id="notifPanel" hidden><div class="notif-head">Notifications</div><div id="notifList"><div class="notif-head muted small" style="font-weight:400;">Loading&hellip;</div></div></div>
<script>
(function () {
  document.addEventListener("click", function (e) {
    var o = e.target.closest("[data-open]");
    if (o) { e.preventDefault(); document.getElementById(o.dataset.open).showModal(); }
    var c = e.target.closest("[data-close]");
    if (c) { e.preventDefault(); c.closest("dialog").close(); }
  });
  document.querySelectorAll("dialog.modal").forEach(function (d) {
    d.addEventListener("click", function (e) { if (e.target === d) d.close(); });
  });
  document.querySelectorAll("[data-confirm]").forEach(function (inp) {
    var btn = document.getElementById(inp.dataset.confirmButton);
    btn.disabled = true;
    inp.addEventListener("input", function () { btn.disabled = inp.value.trim() !== inp.dataset.confirm; });
  });

  // Search palette (Ctrl/Cmd+K or the top search box)
  var pal = document.getElementById("palette"), q = document.getElementById("palQ"), list = document.getElementById("palList");
  var items = null, sel = 0, shown = [];
  function esc(t) { var d = document.createElement("div"); d.textContent = t; return d.innerHTML; }
  function render() {
    var t = q.value.trim().toLowerCase(), groups = {};
    shown = (items || []).filter(function (it) { return !t || (it.label + " " + (it.sub || "")).toLowerCase().indexOf(t) !== -1; }).slice(0, 40);
    if (sel >= shown.length) sel = 0;
    var html = "", last = null;
    shown.forEach(function (it, i) {
      if (it.group !== last) { html += '<div class="pal-group">' + esc(it.group) + "</div>"; last = it.group; }
      html += '<a class="pal-item' + (i === sel ? " sel" : "") + '" href="' + it.href + '"><i class="bi ' + it.icon + '"></i>' + esc(it.label) +
        (it.sub ? '<span class="sub">' + esc(it.sub) + "</span>" : "") + "</a>";
    });
    list.innerHTML = items === null ? '<div class="pal-group">Loading&hellip;</div>' : (html || '<div class="pal-group">No matches</div>');
  }
  function openPalette(prefill) {
    q.value = prefill || ""; sel = 0; pal.showModal(); render(); q.focus();
    if (items === null) fetch("/manage/search.json").then(function (r) { return r.json(); }).then(function (d) { items = d; render(); });
  }
  document.addEventListener("keydown", function (e) {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); openPalette(""); }
  });
  var top = document.getElementById("topSearch");
  if (top) top.addEventListener("focus", function () { top.blur(); openPalette(top.value); });
  q.addEventListener("input", function () { sel = 0; render(); });
  q.addEventListener("keydown", function (e) {
    if (e.key === "ArrowDown") { sel = Math.min(sel + 1, shown.length - 1); render(); e.preventDefault(); }
    if (e.key === "ArrowUp") { sel = Math.max(sel - 1, 0); render(); e.preventDefault(); }
    if (e.key === "Enter" && shown[sel]) { location.href = shown[sel].href; }
  });

  // Notifications
  var bell = document.getElementById("bellBtn"), panel = document.getElementById("notifPanel");
  if (bell) {
    fetch("/manage/notifications.json").then(function (r) { return r.json(); }).then(function (d) {
      var count = document.getElementById("bellCount");
      if (d.length) { count.textContent = d.length; count.hidden = false; }
      document.getElementById("notifList").innerHTML = d.length ? d.map(function (n) {
        return '<a href="' + n.href + '"><i class="bi ' + n.icon + '"></i><div><div>' + esc(n.title) + '</div><div class="n-sub">' + esc(n.sub) + "</div></div></a>";
      }).join("") : '<div class="notif-head muted small" style="font-weight:400;">Nothing needs attention.</div>';
    });
    bell.addEventListener("click", function (e) { e.stopPropagation(); panel.hidden = !panel.hidden; });
    document.addEventListener("click", function (e) { if (!panel.hidden && !panel.contains(e.target)) panel.hidden = true; });
  }
})();
</script>"""


def _app_page(title: str, active: str, identity: str, body_html: str, flash: str = "", search: str = "") -> str:
    """Authenticated portal shell: top bar + sidebar + content."""
    return _doc(title, f"""
{_topbar_html(identity, search)}
<div class="layout">
{_sidebar_html(active)}
<main class="content">{_flash_html(flash)}{body_html}</main>
</div>
{_SHELL_JS}""")


def _page(title: str, body_html: str, wide: bool = False) -> str:
    """Minimal shell for the setup wizard and the pre-auth pages (not authorized, signing in) -
    top bar with just the brand, centered content column, no portal navigation."""
    lowered = title.lower()
    in_setup = "github app" in lowered or MANIFEST_NAME.lower() in lowered
    right = '<a href="/manage">Exit setup</a>' if in_setup else ""
    width = ' style="max-width:820px"' if wide else ""
    return _doc(title, f"""
<header class="topbar">
  <a class="brand" href="/"><i class="bi bi-hexagon-fill"></i>{html.escape(MANIFEST_NAME)}</a>
  <div class="top-right">{right}</div>
</header>
<main class="setup-main"{width}>{body_html}</main>
<script>
document.addEventListener("click", function (e) {{
  var o = e.target.closest("[data-open]"); if (o) {{ e.preventDefault(); document.getElementById(o.dataset.open).showModal(); }}
  var c = e.target.closest("[data-close]"); if (c) {{ e.preventDefault(); c.closest("dialog").close(); }}
}});
</script>""")


_WIZARD_STEPS = ["Learn", "Create", "Install"]


def _wizard_html(active: int) -> str:
    """active is 1-indexed (1=Learn, 2=Create, 3=Install). A step before `active` renders
    done (filled dot + checkmark), the active step is highlighted, later steps are dimmed -
    same three steps always shown so the admin always knows where they are and what's left,
    rather than landing on an unexplained form or an unexplained checklist."""
    parts = []
    for i, label in enumerate(_WIZARD_STEPS, start=1):
        state = "done" if i < active else "active" if i == active else ""
        dot = "&#10003;" if i < active else str(i)
        parts.append(f'<div class="wizard-step {state}"><div class="dot">{dot}</div><div class="label">{label}</div></div>')
        if i < len(_WIZARD_STEPS):
            parts.append(f'<div class="wizard-line {"done" if i < active else ""}"></div>')
    return f'<div class="wizard">{"".join(parts)}</div>'


def _install_checklist_html(known_slug: str = None) -> str:
    """Shared by the fresh-creation confirmation page and a later /setup or /manage revisit
    (e.g. to install on an org added to allowedOrgs afterward) - both just need the install
    links. `known_slug` lets the fresh-creation caller pass the slug it just got back from
    GitHub directly, instead of reading it straight back from the mounted Secret volume -
    confirmed live that a brand-new key written to a Secret isn't visible on disk to this pod
    for roughly 60-90s (the same kubelet secret-sync lag that bit app_id earlier this session),
    so reading it back in the SAME request that just wrote it returned empty and broke every
    install link with a blank slug (https://github.com/apps//installations/new/...). A later
    revisit (no known_slug) has had plenty of time for the mount to catch up, so it still reads
    from the Secret as before."""
    orgs = sorted(ALLOWED_ORGS)
    org_ids = resolve_org_ids(orgs)
    # Checked by default - the common case is "install everywhere this receiver is configured
    # for". Each checkbox's own install link already targets that one org directly
    # (?target_id=...) when resolve_org_ids() found it, so ticking several and clicking once
    # opens one GitHub tab per org, each landing straight on that org's consent screen - not
    # GitHub's generic account-switcher. GitHub still has no API to actually grant the install
    # itself; this only removes the "find the right URL per org" busywork, not the consent
    # click itself.
    checkboxes_html = "".join(
        f'<li><label class="check"><input type="checkbox" class="org-check" value="{install_url_for_org(o, org_ids, known_slug)}" checked> '
        f'<code>{o}</code>{"" if o in org_ids else " (could not resolve - will use the generic picker)"}</label></li>'
        for o in orgs
    )
    return f"""
<details class="org-dropdown" open>
  <summary>Organizations to install on ({len(orgs)})</summary>
  <ul style="list-style:none; padding-left:0;">{checkboxes_html}</ul>
</details>
<button class="btn" type="button" onclick="
  document.querySelectorAll('.org-check:checked').forEach(function(cb) {{ window.open(cb.value, '_blank'); }});
">Install on checked orgs &rarr;</button>
<p class="muted small" style="margin-top:1rem;">Opens one GitHub tab per checked org
(your browser may ask to allow pop-ups for multiple) - pick "All repositories" in each so new
repos are covered automatically.</p>
<p>Once installed, creating a new repo in that org automatically sets up OIDC Trusted
Publishing and Consuming for it (write + read) - Zero Trust, no secrets to manage. No further
action here.</p>"""


class Handler(BaseHTTPRequestHandler):
    def _respond(self, status: int, message: str, content_type: str = "text/plain") -> None:
        body = message.encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        print(f"{status} {self.path}", flush=True)

    def _handle_favicon(self):
        # Deliberately NOT behind _require_manager() - a browser requests this unconditionally
        # on every page, including unauthenticated ones, so gating it would just add a pointless
        # 401 to every page load's network tab.
        try:
            with open("/scripts/favicon.png", "rb") as f:
                body = f.read()
        except FileNotFoundError:
            self._respond(404, "not found")
            return
        self.send_response(200)
        self.send_header("Content-Type", "image/png")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "public, max-age=86400")
        self.end_headers()
        self.wfile.write(body)
        print(f"200 {self.path}", flush=True)

    def _handle_pwa_file(self):
        # Ungated on purpose (see ingress.yaml): the browser fetches these itself, and they hold
        # only the app name, colours and brand icons.
        if self.path == "/manifest.webmanifest":
            body = json.dumps(PWA_MANIFEST, indent=2).encode()
            content_type = "application/manifest+json"
        else:
            try:
                with open(f"/scripts/{self.path.lstrip('/')}", "rb") as f:
                    body = f.read()
            except FileNotFoundError:
                self._respond(404, "not found")
                return
            content_type = "image/png"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "public, max-age=3600")
        self.end_headers()
        self.wfile.write(body)
        print(f"200 {self.path}", flush=True)

    def _require_manager(self):
        """Guard for every /setup and /manage* request. Returns the caller's identity string
        when authorized; otherwise renders the right response itself and returns None - every
        caller must `return` immediately when this returns None, never fall through to the
        real handler."""
        identity = current_identity(self)
        candidates = current_identity_candidates(self)
        if not identity:
            self._respond(
                403,
                "No identity forwarded by the auth gateway - this endpoint must be reached "
                "through the SSO-gated Ingress (oauth2-proxy's forwardAuth), not directly.",
            )
            return None
        managers = read_managers()
        if not managers:
            # Bootstrap: nobody's been granted access yet. Seed every GitHub org owner across
            # allowedOrgs as a default manager (needs the App's members:read permission - an
            # already-installed App without it yet just contributes nothing here, logged, not
            # fatal - see list_org_owners()), plus the current visitor regardless, so this
            # never locks someone out even when that lookup comes back empty.
            seeded = {identity}
            for org in sorted(ALLOWED_ORGS):
                seeded.update(login.lower() for login in list_org_owners(org))
            write_managers(sorted(seeded))
            return identity
        if any(manager_entry_matches(m, candidates) for m in managers):
            return identity
        managers_html = "".join(f"<li><code>{html.escape(m)}</code></li>" for m in managers)
        self._respond(
            403,
            _page("Not authorized", f"""
<h1>Not authorized</h1>
<div class="card">
<p>Signed in as <code>{html.escape(identity)}</code>, but that's not on the manager list for
this receiver. Ask one of the current managers to add you from
<a href="/manage">/manage</a>:</p>
<ul class="docs-list">{managers_html}</ul>
</div>"""),
            content_type="text/html",
        )
        return None

    def do_GET(self):
        if self.path == "/healthz":
            self._respond(200, "ok")
        elif self.path == "/favicon.png":
            self._handle_favicon()
        elif self.path in PWA_FILES:
            self._handle_pwa_file()
        elif self.path == "/":
            self._handle_root()
        elif self.path == "/setup" or self.path.startswith("/setup?"):
            self._handle_setup()
        elif self.path.startswith("/github-app-callback"):
            self._handle_callback()
        elif self.path.startswith("/manage/accounts?"):
            self._handle_account_detail()
        elif self.path.startswith("/manage/activity/run?"):
            self._handle_activity_run()
        elif self.path.startswith("/manage/packages/detail?"):
            self._handle_package_detail()
        elif self.path in ("/manage/search.json", "/manage/notifications.json", "/manage/directory.json", "/manage/audit.csv"):
            self._handle_data(self.path)
        elif self.path.split("?", 1)[0] in _MANAGE_ROUTES:
            parts = urllib.parse.urlsplit(self.path)
            query = {k: v[0] for k, v in urllib.parse.parse_qs(parts.query).items()}
            self._show(_MANAGE_ROUTES[parts.path], query=query)
        elif self.path == "/login-redirect" or self.path.startswith("/login-redirect?"):
            self._handle_login_redirect()
        else:
            self._respond(404, "not found")

    def _handle_login_redirect(self):
        # Deliberately NOT behind _require_manager() - this is what shows an UNauthenticated
        # visitor before they've logged in at all; gating it would redirect-loop. Shown by
        # setup-auth.yaml's Traefik `errors` Middleware in place of oauth2-proxy's own raw
        # Go-stdlib redirect stub (a bare, unstyled "<a href>Found</a>." the browser never
        # auto-follows - confirmed live, a real visitor had to click it by hand). oauth2-proxy
        # itself still does the actual OIDC/PKCE work completely unchanged; this only replaces
        # the few seconds before that with a branded page instead of a dead-looking link.
        query = self.path.split("?", 1)[1] if "?" in self.path else ""
        params = dict(p.split("=", 1) for p in query.split("&") if "=" in p)
        rd = params.get("rd", "")
        target = f"{PUBLIC_BASE_URL}/oauth2/start?rd={rd}"
        self._respond(
            200,
            _page("Signing you in", f"""
<div style="text-align:center; padding:3rem 0;">
<div class="spinner" style="margin:0 auto 1.5rem; width:36px; height:36px; border:3px solid #eee;
  border-top-color:var(--accent-color); border-radius:50%; animation:spin 0.8s linear infinite;"></div>
<style>@keyframes spin {{ to {{ transform:rotate(360deg); }} }}</style>
<h1>Signing you in&hellip;</h1>
<p class="muted">Redirecting to Keycloak in a moment.
<a href="{html.escape(target)}">Continue now</a> if nothing happens.</p>
</div>
<script>setTimeout(function () {{ location.href = {json.dumps(target)}; }}, 5000);</script>"""),
            content_type="text/html",
        )

    def _handle_root(self):
        # Deliberately NOT behind _require_manager() - a public landing page (what this
        # service is, nothing sensitive). The log panel is an illustrative example, not live
        # data: real CR names are repo names, and some repos are private - this page must
        # never list them to an unauthenticated visitor.
        org = OWNER_ORG
        example = [
            ("12:04:11", "webhook", "", f"repository.created {org}/ITL.Docs"),
            ("12:04:11", "receiver", "", "created ciintegration/itl-docs-ci"),
            ("12:05:00", "reconcile", "", "oidc authorized integration registered"),
            ("12:05:02", "reconcile", "", "team ci-write-itl-docs · write"),
            ("12:05:02", "ready", " ok", "itl-docs-ci"),
        ]
        log_html = "".join(
            f'<div class="logline"><span class="t">{t}</span><span class="k{cls}">{k}</span><span class="v">{html.escape(v)}</span></div>'
            for t, k, cls, v in example
        )
        app_ok = github_app_configured()
        body = f"""
<section class="hero">
  <div class="wrap">
    <nav class="l-nav">
      <a class="brand" href="/"><i class="bi bi-hexagon-fill"></i>ITlusions<span style="color:var(--accent)">.</span></a>
      <a class="navlink" href="#how">How it works</a>
      <a class="navlink" href="#sets-up">What it sets up</a>
      <a class="btn btn-signin" href="/manage">Sign in</a>
    </nav>
    <div class="hero-grid">
      <div>
        <div class="kicker">Zero-touch CI onboarding</div>
        <h1>Every new repo gets CI access<em>.</em><br>Automatically<em>.</em></h1>
        <p class="lead">A GitHub App watches {html.escape(org)} for new repositories and wires up their CI access.
          No static tokens, no manual onboarding per repo.</p>
        <div class="actions">
          <a class="btn" href="/manage">Open portal</a>
          <a class="btn btn-dark" href="/setup">{"Set up GitHub App" if not app_ok else "GitHub App setup"}</a>
        </div>
      </div>
      <div class="logpanel">
        <div class="logpanel-head"><span><i class="bi bi-terminal"></i> ci-integration-reconciler</span><span class="small">example</span></div>
        <div class="logpanel-body">{log_html}</div>
      </div>
    </div>
  </div>
</section>
<section class="how" id="how">
  <div class="wrap">
    <div class="kicker" style="color:#8a8a8a;">How it works</div>
    <h2>Three steps, one of them yours</h2>
    <div class="steps">
      <div class="step"><div class="step-num">01 <i class="bi bi-github"></i></div><h3>Create a repository</h3>
        <p>GitHub sends a <code>repository.created</code> event to this receiver.</p></div>
      <div class="step"><div class="step-num">02 <i class="bi bi-file-earmark-code"></i></div><h3>CIIntegration is written</h3>
        <p>The receiver creates a CR with the org defaults for auth, team and scope.</p></div>
      <div class="step"><div class="step-num">03 <i class="bi bi-shield-check"></i></div><h3>Access is granted</h3>
        <p>The reconciler sets up OIDC trusted publishing and per-repo team access.</p></div>
    </div>
    <div class="steps" id="sets-up" style="margin-top:16px;">
      <div class="step"><h3>OIDC trusted publishing</h3><p>CI exchanges its short-lived GitHub Actions token for registry credentials on the fly - nothing stored in repo secrets.</p></div>
      <div class="step"><h3>Per-repo access</h3><p>Each identity gets its own Forgejo team scoped to its repo, read or write.</p></div>
      <div class="step"><h3>Read companion</h3><p>A separate read-only integration so pulling packages never needs write access.</p></div>
    </div>
  </div>
</section>
<footer class="l-foot"><div class="wrap">
  <span><span class="dot green"></span> Receiver healthy · GitHub App {"configured" if app_ok else "not configured"}</span>
  <span>&copy; ITlusions</span>
</div></footer>"""
        self._respond(200, _doc("Zero-touch CI onboarding", body), content_type="text/html")

    def _handle_setup(self):
        if self._require_manager() is None:
            return
        query = self.path.split("?", 1)[1] if "?" in self.path else ""
        params = dict(p.split("=", 1) for p in query.split("&") if "=" in p)
        step = params.get("step", "")

        if github_app_configured():
            app_id = (read_credential("app_id") or "?").strip()
            self._respond(
                200,
                _page("GitHub App already configured", f"""
{_wizard_html(3)}
<h1>Already set up</h1>
<div class="card">
<p>A GitHub App is already configured (id <code>{app_id}</code>, Secret
<code>{CREDENTIALS_SECRET_NAME}</code>) - re-running the create flow would make a SECOND,
separate App, so this just re-shows the install step below (e.g. for an org added to
<code>allowedOrgs</code> since the App was created; delete the Secret first if you actually
mean to replace the App itself).</p>
{_install_checklist_html()}
</div>"""),
                content_type="text/html",
            )
            return

        if step != "create":
            # Step 1: land here first, every time - explain what this is and what it's about
            # to do, before showing any button to click. GitHub's own manifest form (step 2)
            # is one click away, not the first thing shown.
            self._respond(
                200,
                _page(f"Set up {MANIFEST_NAME}", f"""
{_wizard_html(1)}
<h1>Zero-touch CI onboarding for {OWNER_ORG}</h1>
<div class="card">
<p>This wizard creates one GitHub App that watches for new repositories in
<b>{OWNER_ORG}</b> and automatically wires up their CI access - no static tokens, no manual
onboarding per repo.</p>
<h3 style="font-family:var(--heading-font); font-size:1rem; margin-top:1.5rem;">What it sets up</h3>
<ul class="docs-list">
<li><b>OIDC Trusted Publishing and Consuming</b> - a repo's CI workflow exchanges its own
short-lived GitHub Actions OIDC token for credentials on the fly. Zero Trust: no
npm/PyPI/Docker secret sitting in the repo to leak or rotate.</li>
<li>A GitHub App with exactly one permission (<code>metadata: read</code>) and one webhook
event (<code>repository</code>) - just enough to notice a new repo, nothing more. It never
calls the GitHub API with write access; provisioning happens through this cluster's own RBAC.</li>
<li>A <code>CIIntegration</code> custom resource per new repo, applied automatically the
moment the webhook fires - that's what actually grants the write + read CI access.</li>
</ul>
<h3 style="font-family:var(--heading-font); font-size:1rem; margin-top:1.5rem;">How this wizard works</h3>
<ol>
<li><b>Create</b> - review GitHub's own confirmation page and click "Create GitHub App".
Credentials come straight back here, nothing to copy-paste.</li>
<li><b>Install</b> - pick which org(s) in <code>allowedOrgs</code> to install it on. A
separate, deliberate consent step GitHub has no API to automate - this wizard gets you
straight to the right page per org instead of leaving you to find it.</li>
</ol>
<h3 style="margin-top:1.5rem;">Permissions requested</h3>
<p>{"".join(f'<span class="perm">{html.escape(k)}: {html.escape(v)}</span>' for k, v in github_app_manifest()["default_permissions"].items())}</p>
<p class="muted small">Reference: <code>templates/ci-integrations/webhook-receiver/README.md</code>
in this chart has the full manifest-flow and RBAC details, for anyone changing this later.</p>
</div>
<div style="display:flex; justify-content:space-between; margin-top:16px;">
  <a class="btn btn-ghost" href="/">Back</a>
  <a class="btn" href="/setup?step=create">Next: Create</a>
</div>"""),
                content_type="text/html",
            )
            return

        # Step 2: the actual manifest-review form.
        manifest_json = json.dumps(github_app_manifest())
        self._respond(
            200,
            _page(f"Create the {MANIFEST_NAME} GitHub App", f"""
{_wizard_html(2)}
<h1>Create the {MANIFEST_NAME} GitHub App</h1>
<div class="card">
<p>This creates a new GitHub App owned by the <b>{OWNER_ORG}</b> org, with the webhook and
permissions already filled in from this chart's own configuration - name, webhook URL, the
single <code>metadata: read</code> permission, and the <code>repository</code> event. Review
on GitHub's own confirmation page next, then click "Create GitHub App" there. GitHub redirects
back here afterward and this flow finishes automatically - nothing to copy-paste.</p>
<p style="background:#fff8e6; border:1px solid #ffe4a3; border-radius:8px; padding:.9rem 1rem;">
<b>One thing the manifest can't pre-fill:</b> GitHub has no manifest field or API for an App's
logo - it's upload-only. On the confirmation page you're about to see, there's a logo upload
widget near the top; grab
<a href="{ICON_URL}" target="_blank">the same icon used on itlusions.nl</a> and drop it in
there before clicking "Create GitHub App", so the App doesn't end up with GitHub's default
icon.</p>
<form action="https://github.com/organizations/{OWNER_ORG}/settings/apps/new" method="post">
  <input type="hidden" name="manifest" value="{html.escape(manifest_json, quote=True)}">
  <button class="btn" type="submit">Review and create on GitHub</button>
</form>
</div>

<p style="margin-top:16px;"><button class="btn btn-outline" type="button" data-open="importCreds"><i class="bi bi-box-arrow-in-down"></i>Already have an App? Import its credentials</button></p>
<dialog class="modal" id="importCreds" style="width:min(600px, calc(100vw - 32px));">
  <div class="modal-head"><h3>Import App credentials</h3><button class="x" type="button" data-close aria-label="Close"><i class="bi bi-x-lg"></i></button></div>
  <div class="modal-body">
  <p class="muted small">For when someone else already created the App
  (another operator, a secrets pipeline, or you creating it directly on github.com yourself)
  and you just need to hand its credentials to this cluster - no browser click-through, no
  GitHub login needed here at all. Paste the six values GitHub gave at creation time.</p>
  <form method="post" action="/setup/import">
    <p><input type="text" name="app_id" placeholder="App ID" required style="width:100%;"></p>
    <p><input type="text" name="client_id" placeholder="Client ID" required style="width:100%;"></p>
    <p><input type="text" name="client_secret" placeholder="Client secret" required style="width:100%;"></p>
    <p><input type="text" name="webhook_secret" placeholder="Webhook secret" required style="width:100%;"></p>
    <p><input type="text" name="slug" placeholder="App slug (from its github.com/apps/&lt;slug&gt; URL)" required style="width:100%;"></p>
    <p>
      <input type="file" accept=".pem,.key,.txt" id="pemFile" style="margin-bottom:.4rem;">
      <span class="muted">- drop the private key .pem file here, or paste its text directly below</span>
    </p>
    <p><textarea name="pem" id="pemText" placeholder="-----BEGIN RSA PRIVATE KEY-----..." required rows="6" style="width:100%; font-family:monospace; font-size:.8rem;"></textarea></p>
    <script>
      document.getElementById("pemFile").addEventListener("change", function (e) {{
        var file = e.target.files[0];
        if (!file) return;
        var reader = new FileReader();
        reader.onload = function () {{ document.getElementById("pemText").value = reader.result; }};
        reader.readAsText(file);
      }});
    </script>
    <div class="modal-foot" style="margin:16px -18px -16px;"><button class="btn btn-ghost" type="button" data-close>Cancel</button><button class="btn" type="submit">Import credentials</button></div>
  </form>
  </div>
</dialog>"""),
            content_type="text/html",
        )

    def _handle_setup_import(self):
        identity = self._require_manager()
        if identity is None:
            return
        if github_app_configured():
            self._handle_setup()
            return
        params = self._read_form()
        required = ["app_id", "client_id", "client_secret", "webhook_secret", "slug", "pem"]
        missing = [k for k in required if not params.get(k, "").strip()]
        if missing:
            self._respond(400, f"missing required field(s): {', '.join(missing)}")
            return
        store_app_credentials({k: params[k].strip() for k in required})
        append_audit(identity, "Imported App credentials", f"{params['slug'].strip()} ({params['app_id'].strip()})")
        self._respond(
            200,
            _page("GitHub App credentials imported", f"""
{_wizard_html(3)}
<h1>&#10003; Credentials imported</h1>
<div class="card">
<p>Stored - nothing was created or changed on GitHub's side, this cluster just now knows
about an App that already exists. If it isn't installed on an org yet, do that here:</p>
{_install_checklist_html(known_slug=params["slug"].strip())}
</div>"""),
            content_type="text/html",
        )

    def _handle_callback(self):
        query = self.path.split("?", 1)[1] if "?" in self.path else ""
        params = dict(p.split("=", 1) for p in query.split("&") if "=" in p)
        code = params.get("code")
        if not code:
            self._respond(400, "missing ?code= - this endpoint is only meant to be hit by " "GitHub's own redirect after /setup")
            return
        try:
            conversion = exchange_manifest_code(code)
            store_app_credentials({
                "app_id": conversion["id"],
                "client_id": conversion["client_id"],
                "client_secret": conversion["client_secret"],
                "webhook_secret": conversion["webhook_secret"],
                "pem": conversion["pem"],
                "slug": conversion["slug"],
            })
            app_name = conversion.get("name", MANIFEST_NAME)
            app_id = conversion["id"]
            append_audit(current_identity(self) or "setup wizard", "Created GitHub App", f"{conversion['slug']} ({app_id})")
            self._respond(
                200,
                _page("GitHub App created", f"""
{_wizard_html(3)}
<h1>&#10003; App created</h1>
<div class="card">
<p><b>{app_name}</b> (id <code>{app_id}</code>) is live - its credentials are stored, nothing
to copy-paste. One step left, and GitHub has no API to automate it (installing an App is a
deliberate, separate consent action from creating one) - but you can do every org in one go:</p>
{_install_checklist_html(known_slug=conversion["slug"])}
</div>"""),
                content_type="text/html",
            )
        except urllib.error.HTTPError as e:
            self._respond(502, f"GitHub rejected the code exchange: HTTP {e.code} {e.read().decode(errors='replace')}")
        except Exception as e:  # noqa: BLE001 - must always answer, never hang/crash
            self._respond(500, f"failed: {e}")

    def _handle_manage(self, flash: str = ""):
        self._show("dashboard", flash=flash)

    def _show(self, page: str, flash: str = "", query: dict = None):
        """Every /manage/* portal page goes through here: auth check, then the page's own
        renderer, wrapped in the shared portal shell (top bar + sidebar)."""
        identity = self._require_manager()
        if identity is None:
            return
        query = query or {}
        renderers = {
            "dashboard": ("Dashboard", self._page_dashboard),
            "overview": ("Overview", self._page_overview),
            "integrations": ("Integrations", self._page_integrations),
            "packages": ("Packages", self._page_packages),
            "reprovision": ("Re-provision", self._page_reprovision),
            "activity": ("Activity", self._page_activity),
            "webhooks": ("Webhook deliveries", self._page_webhooks),
            "audit": ("Audit log", self._page_audit),
            "managers": ("Managers", self._page_managers),
            "configuration": ("Configuration", self._page_configuration),
        }
        title, render = renderers[page]
        body = render(identity, query)
        search = query.get("q", "") if page == "integrations" else ""
        self._respond(200, _app_page(title, page, identity, body, flash=flash, search=search),
                      content_type="text/html")

    def _display_name(self, identity: str) -> str:
        preferred = (self.headers.get("X-Auth-Request-Preferred-Username") or "").strip()
        return preferred or identity.split("@", 1)[0]

    # ── Dashboard ───────────────────────────────────────────
    def _page_dashboard(self, identity: str, query: dict) -> str:
        cis = list_ciintegrations()
        total = len(cis)
        ready = [ci for ci in cis if ci["phase"] == "Ready"]
        failed = [ci for ci in cis if ci["phase"] == "Failed"]
        pending = [ci for ci in cis if ci["phase"] not in ("Ready", "Failed")]
        week_ago = datetime.now(timezone.utc).timestamp() - 7 * 86400
        new_this_week = sum(1 for ci in cis if _parse_ts(ci["age"]) and _parse_ts(ci["age"]).timestamp() > week_ago)
        last = max((ci["lastReconcileTime"] for ci in cis if _parse_ts(ci["lastReconcileTime"])),
                   key=lambda ts: _parse_ts(ts), default="")
        pct = f"{round(100 * len(ready) / total)}% of total" if total else "no integrations yet"

        tiles = f"""
<div class="tiles">
  <div class="tile"><div class="tile-label">Integrations</div><div class="tile-value">{total}</div>
    <div class="tile-sub">{f"+{new_this_week} this week" if new_this_week else "none new this week"}</div></div>
  <div class="tile green"><div class="tile-label">Ready</div><div class="tile-value">{len(ready)}</div>
    <div class="tile-sub">{pct}</div></div>
  <div class="tile{" red" if failed else ""}"><div class="tile-label">Failed</div><div class="tile-value">{len(failed)}</div>
    <div class="tile-sub">{html.escape(failed[0]["name"]) if failed else "nothing failing"}</div></div>
  <div class="tile"><div class="tile-label">Last reconcile</div><div class="tile-value">{_ago(last, short=True)}</div>
    <div class="tile-sub">most recent CR reconcile</div></div>
</div>"""

        # Reconciler runs: one bar per Job the cluster still keeps (its own history limits
        # decide how many), height = how long that run took, colour = outcome.
        runs = list(reversed(list_recent_reconciler_runs(limit=30)))
        durations = []
        for r in runs:
            start, end = _parse_ts(r["startTime"]), _parse_ts(r["completionTime"])
            # A failed Job never gets a completionTime - only a genuinely running one is
            # measured up to now; otherwise the duration is unknown and drawn as a stub.
            if start and not end and r["outcome"] == "running":
                end = datetime.now(timezone.utc)
            durations.append(max(1, int((end - start).total_seconds())) if start and end else 0)
        longest = max(durations, default=1)
        longest = max(longest, 1)
        bars = "".join(
            f'<div class="bar {r["outcome"] if r["outcome"] != "succeeded" else ""}" '
            f'style="height:{max(8, round(100 * d / longest)) if d else 8}%" '
            f'title="{html.escape(r["name"])} - {r["outcome"]}, {f"{d}s" if d else "duration unknown"}"></div>'
            for r, d in zip(runs, durations)
        )
        runs_html = (
            f"""<div class="bars">{bars}</div>
<div class="bar-axis"><span>{html.escape(_ago(runs[0]["startTime"])) if runs else ""}</span><span>now</span></div>"""
            if runs else '<p class="muted">No reconciler runs found.</p>'
        )

        attention = _attention_items(cis)
        attention_html = "".join(
            f"""<div class="attn"><i class="bi {a['icon']}"></i>
  <div class="a-body"><div class="a-title">{html.escape(a['title'])}</div><div class="a-sub">{html.escape(a['sub'])}</div></div>
  <div class="small"><a href="{html.escape(a['href'])}"{' target="_blank"' if a['href'].startswith('http') else ''}>{a['action']}</a></div></div>"""
            for a in attention
        ) or '<div class="attn"><i class="bi bi-check-circle ok"></i><div class="a-body"><div class="a-title">All clear</div><div class="a-sub">Every integration is Ready and the App is installed on every allowed org.</div></div></div>'

        recent = sorted(cis, key=lambda c: c["age"] or "", reverse=True)[:5]
        recent_html = "".join(
            f'<div class="list-row"><a href="{_account_url(ci["namespace"], ci["name"])}">{html.escape(_ci_repo_label(ci))}</a>'
            f'<span class="muted">{_when(ci["age"])}</span></div>'
            for ci in recent
        ) or '<p class="muted">Nothing onboarded yet.</p>'

        strategies = {}
        for ci in cis:
            strategies[ci["authStrategy"] or "unset"] = strategies.get(ci["authStrategy"] or "unset", 0) + 1
        dist_html = "".join(
            f"""<div class="dist"><div class="dist-head"><span>{html.escape(name)}</span><span>{count}</span></div>
<div class="dist-track"><div class="dist-fill" style="width:{round(100 * count / total)}%"></div></div></div>"""
            for name, count in sorted(strategies.items(), key=lambda kv: -kv[1])
        ) or '<p class="muted">No integrations yet.</p>'

        return f"""
<div class="page-head">
  <div><div class="eyebrow">Welcome back, {html.escape(self._display_name(identity))}</div><h1>Dashboard</h1></div>
  <div class="actions"><a class="btn btn-outline" href="/manage"><i class="bi bi-arrow-clockwise"></i>Refresh</a></div>
</div>
{tiles}
<div class="grid-2">
  <div class="card">
    <div class="card-title"><h3>Reconciler runs</h3><div class="legend"><span>succeeded</span><span class="l-failed">failed</span></div></div>
    <div class="muted small">Recent <code>ci-integration-reconciler</code> Jobs, oldest left - bar height is run duration.</div>
    {runs_html}
  </div>
  <div class="card"><div class="card-title"><h3>Needs attention</h3></div>{attention_html}</div>
</div>
<div class="grid-2">
  <div class="card"><div class="card-title"><h3>Recently onboarded</h3><a class="small" href="/manage/integrations">All integrations</a></div>{recent_html}</div>
  <div class="card"><div class="card-title"><h3>Auth strategy</h3></div>{dist_html}</div>
</div>"""

    # ── Overview ────────────────────────────────────────────
    def _page_overview(self, identity: str, query: dict) -> str:
        configured = github_app_configured()
        cis = list_ciintegrations()
        managers = read_managers() or []
        slug = (read_credential("slug") or "").strip() if configured else ""
        app_id = (read_credential("app_id") or "").strip() if configured else ""
        ready = sum(1 for ci in cis if ci["phase"] == "Ready")
        open_app = (f'<a class="btn btn-outline" href="https://github.com/apps/{html.escape(slug)}" target="_blank">'
                    f'<i class="bi bi-github"></i>Open App on GitHub</a>') if slug else ""
        if configured:
            app_card = f"""<div class="card"><div class="card-title"><h3>GitHub App</h3></div>
<p style="margin:0 0 8px;"><span class="pill pill-green">Configured</span>
  <span class="small">webhook <code>{html.escape(PUBLIC_BASE_URL)}/github-webhook</code></span></p>
<p class="muted small">Credentials stored in Secret <code>{html.escape(CREDENTIALS_SECRET_NAME)}</code>.</p>
<button class="btn btn-ghost" type="button" data-open="removeApp">Remove App configuration</button></div>
{_modal("removeApp", "Remove App configuration", f"""
<p class="danger-note">This forgets the stored App credentials (Secret <code>{html.escape(CREDENTIALS_SECRET_NAME)}</code>)
so setup can configure a new App. New repos stop being onboarded until then.</p>
<p class="small">It does <b>not</b> touch existing CIIntegrations, and does not delete or uninstall the App on GitHub -
do that on github.com if you mean to retire it.</p>
{_confirm_field(slug or MANIFEST_NAME, "removeAppBtn")}""",
  '<button class="btn btn-ghost" type="button" data-close>Cancel</button>'
  '<button class="btn btn-danger" type="submit" id="removeAppBtn">Remove configuration</button>',
  action="/manage/app/remove")}"""
        else:
            app_card = """<div class="card"><div class="card-title"><h3>GitHub App</h3></div>
<p><span class="pill pill-amber">Not configured</span></p>
<p class="muted small">No App credentials stored yet - nothing is being onboarded automatically.</p>
<a class="btn" href="/setup">Run setup &rarr;</a></div>"""

        orgs = sorted(ALLOWED_ORGS)
        rows, missing = [], []
        for org in orgs:
            state = app_installed_on(org)
            pill = ('<span class="pill pill-green">Installed</span>' if state is True
                    else '<span class="pill pill-amber">Not installed</span>' if state is False
                    else '<span class="pill pill-neutral">Unknown</span>')
            if state is False:
                missing.append(org)
            rows.append(f'<div class="list-row"><code>{html.escape(org)}</code>{pill}</div>')
        install_btns = ""
        if missing:
            org_ids = resolve_org_ids(missing)
            install_btns = "".join(
                f'<a class="btn" style="margin-top:10px;" href="{html.escape(install_url_for_org(o, org_ids))}" target="_blank">Install on {html.escape(o)} &rarr;</a> '
                for o in missing
            )
        installs_card = f"""<div class="card"><div class="card-title"><h3>Installations</h3></div>
{"".join(rows) or '<p class="muted">No allowed orgs configured.</p>'}{install_btns}</div>"""

        return f"""
<div class="page-head">
  <div><div class="eyebrow">Manage</div><h1>Overview</h1></div>
  <div class="actions">
    <a class="btn btn-outline" href="/manage/reprovision"><i class="bi bi-arrow-repeat"></i>Re-provision</a>
    <form method="post" action="/manage/managers/sync-owners" style="margin:0;"><button class="btn btn-outline" type="submit"><i class="bi bi-people"></i>Sync org owners</button></form>
    {open_app}
  </div>
</div>
<div class="band"><dl class="ess" style="--cols:5; margin:0;">
  <div><dt>GitHub App</dt><dd>{html.escape(slug or MANIFEST_NAME)}</dd></div>
  <div><dt>App ID</dt><dd>{html.escape(app_id or "—")}</dd></div>
  <div><dt>Allowed orgs</dt><dd>{html.escape(", ".join(orgs) or "—")}</dd></div>
  <div><dt>CR namespace</dt><dd>{html.escape(CR_NAMESPACE)}</dd></div>
  <div><dt>Webhook events</dt><dd>repository</dd></div>
  <div><dt>Default auth</dt><dd>{html.escape(DEFAULT_AUTH_STRATEGY)}</dd></div>
  <div><dt>Managers</dt><dd>{len(managers)}</dd></div>
  <div><dt>Integrations</dt><dd>{len(cis)} ({ready} ready)</dd></div>
</dl></div>
<div class="grid-2" style="margin-top:0;">{app_card}{installs_card}</div>"""

    # ── Integrations ────────────────────────────────────────
    def _page_integrations(self, identity: str, query: dict) -> str:
        cis = sorted(list_ciintegrations(), key=lambda c: c["name"])
        q = query.get("q", "")
        strategies = sorted({ci["authStrategy"] for ci in cis if ci["authStrategy"]})
        rows = "".join(
            f"""<tr class="row-link" data-href="{_account_url(ci['namespace'], ci['name'])}" data-text="{html.escape((ci['name'] + ' ' + _ci_repo_label(ci)).lower())}"
    data-phase="{html.escape(ci['phase'] if ci['phase'] in ('Ready', 'Failed') else 'Pending')}" data-auth="{html.escape(ci['authStrategy'])}">
  <td><a href="{_account_url(ci['namespace'], ci['name'])}"><b>{html.escape(ci['name'])}</b></a></td>
  <td>{html.escape(_ci_repo_label(ci))}</td>
  <td><code>{html.escape(ci['authStrategy'])}</code></td>
  <td>{'<span class="pill pill-amber">Deleting</span>' if ci.get('deleteRequested') else _phase_pill(ci['phase'])}</td>
  <td class="muted">{_when(ci['lastReconcileTime'])}</td>
  <td class="chev"><i class="bi bi-chevron-right"></i></td>
</tr>"""
            for ci in cis
        )
        auth_opts = "".join(f'<option value="{html.escape(s)}">{html.escape(s)}</option>' for s in strategies)
        return f"""
<div class="page-head">
  <h1>CI integrations <span class="muted" style="font-weight:600;">(<span id="ciCount">{len(cis)}</span>)</span></h1>
  <div class="actions"><a class="btn" href="/manage/reprovision"><i class="bi bi-plus-lg"></i>Re-provision repo</a></div>
</div>
<div class="filters">
  <label class="search"><i class="bi bi-funnel"></i><input type="text" id="fQ" value="{html.escape(q)}" placeholder="Filter by client ID or repo"></label>
  <select id="fPhase"><option value="">Phase: All</option><option>Ready</option><option>Failed</option><option>Pending</option></select>
  <select id="fAuth"><option value="">Auth: All</option>{auth_opts}</select>
</div>
<div class="card" style="padding:0;">
<table class="data" id="ciTable">
  <thead><tr><th>Client ID</th><th>Repo</th><th>Auth</th><th>Phase</th><th>Last reconcile</th><th></th></tr></thead>
  <tbody>{rows or '<tr><td colspan="6" class="muted">No CIIntegration CRs found (or the lookup failed).</td></tr>'}</tbody>
</table>
</div>
<script>
(function () {{
  var q = document.getElementById("fQ"), ph = document.getElementById("fPhase"), au = document.getElementById("fAuth");
  function apply() {{
    var text = q.value.trim().toLowerCase(), shown = 0;
    document.querySelectorAll("#ciTable tbody tr[data-text]").forEach(function (tr) {{
      var ok = (!text || tr.dataset.text.indexOf(text) !== -1)
        && (!ph.value || tr.dataset.phase === ph.value) && (!au.value || tr.dataset.auth === au.value);
      tr.style.display = ok ? "" : "none";
      if (ok) shown++;
    }});
    document.getElementById("ciCount").textContent = shown;
  }}
  [q, ph, au].forEach(function (el) {{ el.addEventListener("input", apply); el.addEventListener("change", apply); }});
  document.querySelectorAll("#ciTable tr.row-link").forEach(function (tr) {{
    tr.addEventListener("click", function (e) {{ if (!e.target.closest("a")) location.href = tr.dataset.href; }});
  }});
  apply();
}})();
</script>"""

    # ── Re-provision ────────────────────────────────────────
    def _page_reprovision(self, identity: str, query: dict) -> str:
        # Looked up live from GitHub (installation_token() is cached per org) rather than
        # free-text org/repo inputs - removes the chance of a typo silently no-oping
        # provision_repo()'s own ALLOWED_ORGS check.
        # provision_repo() derives the CR name from the repo name, so "already onboarded" is
        # exactly "a CR with that name exists" - the same check it makes before skipping.
        existing = {ci["name"] for ci in list_ciintegrations()}
        repo_count, groups = 0, ""
        for org in sorted(ALLOWED_ORGS):
            repos = list_installation_repos(org)
            if not repos:
                continue
            repo_count += len(repos)
            groups += f'<div class="picker-group">{html.escape(org)}</div>'
            for r in repos:
                onboarded = f"{slugify(r)}-ci" in existing
                groups += (f'<label class="picker-row"><input type="checkbox" name="org_repo" value="{html.escape(org)}/{html.escape(r)}"'
                           f' data-exists="{"1" if onboarded else ""}">{html.escape(r)}'
                           + (' <span class="muted small">&middot; onboarded</span>' if onboarded else "") + "</label>")
        if not repo_count:
            picker = ('<div class="card"><p class="muted" style="margin:0;">No repos found via GitHub for any '
                      'configured org - the App may not be installed yet (see <a href="/manage/overview">Overview</a>), '
                      'or the lookup failed.</p></div>')
        else:
            picker = f"""<form method="post" action="/manage/reprovision">
<div class="picker">
  <div class="picker-head"><span>Select repos to re-provision ({repo_count})</span>
    <label class="check small"><input type="checkbox" onclick="
      var c = this.checked; this.closest('.picker').querySelectorAll('input[name=org_repo]').forEach(function (cb) {{ cb.checked = c; }});
    "> Select all</label></div>
  <div class="picker-body">{groups}</div>
</div>
<button class="btn" type="button" style="margin-top:12px;" id="previewBtn">Re-provision selected</button>
{_modal("reprovisionPreview", "Re-provision preview", """<div id="previewBody"></div>""",
  '<button class="btn btn-ghost" type="button" data-close>Cancel</button><button class="btn" type="submit" id="previewConfirm">Re-provision</button>')}
</form>
<script>
(function () {{
  var dlg = document.getElementById("reprovisionPreview");
  document.getElementById("previewBtn").addEventListener("click", function () {{
    var picked = Array.from(document.querySelectorAll("input[name=org_repo]:checked"));
    var fresh = picked.filter(function (cb) {{ return !cb.dataset.exists; }});
    var known = picked.filter(function (cb) {{ return cb.dataset.exists; }});
    function rows(list, label, cls) {{
      return list.map(function (cb) {{ return "<div><span>" + cb.value + '</span><span class="pill ' + cls + '">' + label + "</span></div>"; }}).join("");
    }}
    document.getElementById("previewBody").innerHTML = picked.length
      ? "<p>" + fresh.length + " new integration" + (fresh.length === 1 ? "" : "s") + ", " + known.length + " already onboarded (skipped, left unchanged).</p>"
        + '<div class="preview-list">' + rows(fresh, "new", "pill-green") + rows(known, "skipped", "pill-neutral") + "</div>"
      : '<p class="muted">No repos selected.</p>';
    document.getElementById("previewConfirm").disabled = fresh.length === 0;
    dlg.showModal();
  }});
}})();
</script>"""
        return f"""
<div class="page-head"><div><h1>Re-provision a repo manually</h1>
<p class="muted" style="margin:6px 0 0;">For a repo that existed before the App was installed, or whose webhook
was missed - applies the same default CIIntegration CR <code>/github-webhook</code> would have, skipping any
repo that already has one.</p></div></div>
{picker}"""

    # ── Activity ────────────────────────────────────────────
    def _page_activity(self, identity: str, query: dict) -> str:
        all_runs = list_recent_reconciler_runs(limit=60)
        want = query.get("outcome", "")
        runs = [r for r in all_runs if not want or r["outcome"] == want]
        counts = {k: sum(1 for r in all_runs if r["outcome"] == k) for k in ("failed", "succeeded", "running")}

        def duration(r):
            start, end = _parse_ts(r["startTime"]), _parse_ts(r["completionTime"])
            return f"{int((end - start).total_seconds())}s" if start and end else "—"

        def chip(key, label, n):
            active = " btn-primary" if want == key else " btn-outline"
            href = "/manage/activity" + (f"?outcome={key}" if key else "")
            return f'<a class="btn btn-sm{active}" href="{href}">{label} {n}</a>'
        filters = (chip("", "All", len(all_runs)) + " " + chip("failed", "Failed", counts["failed"]) + " "
                   + chip("succeeded", "Succeeded", counts["succeeded"]) + " " + chip("running", "Running", counts["running"]))
        rows = "".join(
            f"""<tr><td style="width:28px;">{'' if r['outcome'] == 'running' else f'<input type="checkbox" name="name" value="{html.escape(r["name"])}" class="run-check" aria-label="Select {html.escape(r["name"])}">'}</td>
<td><a href="/manage/activity/run?name={urllib.parse.quote(r['name'])}"><code>{html.escape(r['name'])}</code></a></td><td>{_outcome_pill(r['outcome'])}
{f'<div class="muted small">{html.escape(r["reason"])}</div>' if r.get('reason') else ''}</td>
<td>{_when(r['startTime'])}</td><td class="muted">{duration(r)}</td>
<td style="text-align:right;"><a class="btn btn-outline btn-sm" href="/manage/activity/run?name={urllib.parse.quote(r['name'])}">Details</a></td></tr>"""
            for r in runs
        )
        return f"""
<div class="page-head"><h1>Recent reconciler activity</h1><div class="actions">{filters}</div></div>
<form method="post" action="/manage/activity/delete">
<div class="card" style="padding:0; max-width:980px;">
<div style="display:flex;gap:10px;align-items:center;padding:10px 14px;border-bottom:1px solid var(--line);">
  <label class="small" style="display:flex;gap:6px;align-items:center;"><input type="checkbox" id="runAll"> Select all</label>
  <span class="muted small" id="runCount">0 selected</span><span style="flex:1"></span>
  <button class="btn btn-outline btn-sm" type="submit" id="runRemove" disabled><i class="bi bi-trash3"></i>Remove selected</button>
</div>
<table class="data">
  <thead><tr><th></th><th>Reconciler run</th><th>Outcome</th><th>Started</th><th>Duration</th><th></th></tr></thead>
  <tbody>{rows or '<tr><td colspan="6" class="muted">No reconciler runs match.</td></tr>'}</tbody>
</table></div></form>
<script>
(function () {{
  var checks = Array.prototype.slice.call(document.querySelectorAll('.run-check'));
  var all = document.getElementById('runAll'), count = document.getElementById('runCount'), btn = document.getElementById('runRemove');
  function update() {{
    var n = checks.filter(function (c) {{ return c.checked; }}).length;
    count.textContent = n + ' selected'; btn.disabled = n === 0;
    all.checked = n > 0 && n === checks.length;
  }}
  all.addEventListener('change', function () {{ checks.forEach(function (c) {{ c.checked = all.checked; }}); update(); }});
  checks.forEach(function (c) {{ c.addEventListener('change', update); }});
}})();
</script>
<p class="muted small">The reconciler is a CronJob, so this shows only the runs the cluster still keeps under its Job history limits. Open a run for its log and failure details; tick runs and remove them once reviewed. Removing deletes the Job and its logs from the cluster; a running Job is never removed.</p>"""

    def _handle_activity_run(self):
        identity = self._require_manager()
        if identity is None:
            return
        name = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("name", [""])[0]
        run = get_reconciler_run(name)
        if run is None:
            body = ('<div class="page-head"><h1>Reconciler run</h1></div><div class="card"><p style="margin:0;">That run no longer exists, '
                    'or isn\'t a reconciler run. <a href="/manage/activity">Back to activity</a></p></div>')
            self._respond(404, _app_page("Reconciler run", "activity", identity, body), content_type="text/html")
            return
        start, end = _parse_ts(run["startTime"]), _parse_ts(run["completionTime"])
        duration = f"{int((end - start).total_seconds())}s" if start and end else "—"
        remove = (f'<form method="post" action="/manage/activity/delete" style="margin:0;"><input type="hidden" name="name" value="{html.escape(name)}">'
                  f'<button class="btn btn-outline" type="submit"><i class="bi bi-trash3"></i>Remove this run</button></form>'
                  if run["outcome"] != "running" else "")
        log_lines = "".join(f"<div>{html.escape(line)}</div>" for line in run["logs"].splitlines()) or '<div class="muted">No log output.</div>'
        facts = "".join(f"<div><dt>{k}</dt><dd>{v}</dd></div>" for k, v in [
            ("Outcome", _outcome_pill(run["outcome"])),
            ("Started", _when(run["startTime"])),
            ("Finished", _when(run["completionTime"]) if run["completionTime"] else "—"),
            ("Duration", duration),
            ("Pod", f'<code>{html.escape(run["pod"])}</code> {html.escape(run["podPhase"])}' if run["pod"] else "no pod (already cleaned up)"),
            ("Result", html.escape(run["exit"] or ", ".join(run["conditions"]) or "—")),
            ("Attempts", f'{run["attempts"]} pod(s), {run["failedPods"]} failed' if run["attempts"] else "—"),
            ("Why it stopped", html.escape(run["message"] or "—")),
        ])
        body = f"""
<a class="back" href="/manage/activity"><i class="bi bi-arrow-left"></i> Activity</a>
<div class="page-head"><div><h1><code>{html.escape(name)}</code></h1></div><div class="actions">{remove}</div></div>
<div class="card"><dl class="ess" style="--cols:3;">{facts}</dl></div>
<div class="logpanel" style="margin-top:16px;">
  <div class="logpanel-head"><span><i class="bi bi-terminal"></i> reconciler log</span><span class="small">last {RUN_LOG_TAIL_LINES} lines</span></div>
  <div class="logpanel-body" style="max-height:60vh;overflow:auto;white-space:pre-wrap;">{log_lines}</div>
</div>
<p class="muted small">Logs are read live from the Job's pod. Once the Job is removed, or the cluster prunes it, they're gone.</p>"""
        self._respond(200, _app_page("Reconciler run", "activity", identity, body), content_type="text/html")

    def _handle_activity_delete(self, clear_all: bool):
        identity = self._require_manager()
        if identity is None:
            return
        names = [n.strip() for n in self._read_form_multi("name") if n.strip()]
        if clear_all:
            names = [r["name"] for r in list_recent_reconciler_runs(limit=500) if r["outcome"] != "running"]
        deleted, skipped = delete_reconciler_runs(names)
        if deleted:
            append_audit(identity, "Removed reconciler runs", ", ".join(deleted)[:200])
        flash = (f"removed {len(deleted)} run{'s' if len(deleted) != 1 else ''}" if deleted else "nothing removed")
        if skipped:
            flash += f" - skipped {len(skipped)} (still running, already gone, or not a reconciler run)"
        self._show("activity", flash=flash)

    # ── Managers ────────────────────────────────────────────
    def _page_managers(self, identity: str, query: dict) -> str:
        managers = read_managers() or []
        rows = "".join(
            f"""<tr>
  <td>{f'<i class="bi bi-people muted"></i> <code>{html.escape(m)}</code>' if m.startswith(TEAM_MANAGER_PREFIX) else f'<code>{html.escape(m)}</code>'}{' <span class="muted small">(you)</span>' if m == identity else ''}</td>
  <td style="text-align:right;"><form method="post" action="/manage/managers/remove" style="margin:0;">
    <input type="hidden" name="identity" value="{html.escape(m)}">
    <button class="btn btn-ghost btn-sm" type="submit" {"disabled title='at least one manager must remain'" if len(managers) <= 1 else ""}>Remove</button>
  </form></td>
</tr>"""
            for m in managers
        )
        return f"""
<div class="page-head"><h1>Managers ({len(managers)})</h1>
  <div class="actions"><button class="btn" type="button" data-open="addManager"><i class="bi bi-person-plus"></i>Add manager</button></div></div>
<div style="max-width:720px;">
<p class="muted small" style="margin-top:0;">Who may open /setup and /manage. Checked against the identity the SSO
gateway vouches for (email, or GitHub login). An entry can be a person or a whole GitHub team
(<code>team:org/team-slug</code>) - team membership is checked live on GitHub.</p>
<div class="card" style="padding:0;">
<table class="data"><thead><tr><th>Identity</th><th></th></tr></thead><tbody>{rows}</tbody></table>
</div>
<form method="post" action="/manage/managers/sync-owners" style="margin-top:12px;">
  <button class="btn btn-ghost" type="submit">Sync GitHub org owners now &rarr;</button>
  <span class="muted small">Adds every org owner across {html.escape(", ".join(sorted(ALLOWED_ORGS)) or "no configured org")} - needs the App's members:read permission.</span>
</form>
</div>
{_modal("addManager", "Add manager", """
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
<p class="muted small" id="mgrPicked" style="margin:8px 0 0;"></p>""",
  '<button class="btn btn-ghost" type="button" data-close>Cancel</button><button class="btn" type="submit">Add manager</button>',
  action="/manage/managers/add")}
<script>
(function () {{
  var input = document.getElementById("mgrInput"), list = document.getElementById("mgrList"),
      hint = document.getElementById("mgrHint"), picked = document.getElementById("mgrPicked");
  var radios = document.querySelectorAll("#addManager input[name=is_team]");
  var managers = {json.dumps([m.lower() for m in managers])};
  var dir = null, shown = [], sel = 0;
  function kind() {{ return document.querySelector("#addManager input[name=is_team]:checked").value ? "team" : "user"; }}
  function esc(t) {{ var d = document.createElement("div"); d.textContent = t; return d.innerHTML; }}
  function isManager(it) {{ return managers.indexOf(it.kind === "team" ? ("team:" + it.value).toLowerCase() : it.value) !== -1; }}
  function render() {{
    if (dir === null) {{ list.innerHTML = '<div class="ac-empty">Loading GitHub directory&hellip;</div>'; list.hidden = false; return; }}
    var t = input.value.trim().toLowerCase();
    shown = dir.filter(function (it) {{ return it.kind === kind() && (!t || (it.label + " " + it.value + " " + it.sub).toLowerCase().indexOf(t) !== -1); }}).slice(0, 8);
    if (sel >= shown.length) sel = 0;
    list.innerHTML = shown.map(function (it, i) {{
      var already = isManager(it);
      var icon = it.avatar ? '<img src="' + it.avatar + '&s=40" alt="">' : '<i class="bi bi-people"></i>';
      return '<div class="ac-item' + (i === sel ? " sel" : "") + (already ? " disabled" : "") + '" data-i="' + i + '">' + icon +
        '<span>' + esc(it.label) + '</span><span class="sub">' + (already ? "already a manager" : esc(it.sub)) + "</span></div>";
    }}).join("") || '<div class="ac-empty">' + (kind() === "user" ? "No GitHub member matches - an email address works too" : "No team matches") + "</div>";
    list.hidden = false;
  }}
  function pick(i) {{
    var it = shown[i];
    if (!it || isManager(it)) return;
    input.value = it.value;
    picked.textContent = it.kind === "team" ? "Everyone on " + it.label + " (" + it.value + ") gets access - membership is checked live on GitHub." : "";
    list.hidden = true;
  }}
  function load() {{
    if (dir !== null) return;
    fetch("/manage/directory.json").then(function (r) {{ return r.json(); }}).then(function (d) {{ dir = d; render(); }})
      .catch(function () {{ dir = []; render(); }});
  }}
  input.addEventListener("focus", function () {{ load(); render(); }});
  input.addEventListener("input", function () {{ sel = 0; picked.textContent = ""; render(); }});
  input.addEventListener("keydown", function (e) {{
    if (list.hidden) return;
    if (e.key === "ArrowDown") {{ sel = Math.min(sel + 1, shown.length - 1); render(); e.preventDefault(); }}
    else if (e.key === "ArrowUp") {{ sel = Math.max(sel - 1, 0); render(); e.preventDefault(); }}
    else if (e.key === "Enter" && shown[sel]) {{ pick(sel); e.preventDefault(); }}
    else if (e.key === "Escape") {{ list.hidden = true; e.stopPropagation(); e.preventDefault(); }}
  }});
  list.addEventListener("mousedown", function (e) {{
    var row = e.target.closest(".ac-item"); if (row) {{ e.preventDefault(); pick(+row.dataset.i); }}
  }});
  input.addEventListener("blur", function () {{ setTimeout(function () {{ list.hidden = true; }}, 150); }});
  radios.forEach(function (r) {{ r.addEventListener("change", function () {{
    hint.textContent = kind() === "team" ? "Search GitHub teams" : "Search GitHub members, or type an email address";
    input.value = ""; picked.textContent = ""; input.focus();
  }}); }});
  if (location.hash === "#add") document.getElementById("addManager").showModal();
}})();
</script>"""

    # ── Configuration ───────────────────────────────────────
    def _page_configuration(self, identity: str, query: dict) -> str:
        orgs = ", ".join(sorted(ALLOWED_ORGS)) or "—"
        return f"""
<div class="page-head"><div><h1>Configuration</h1>
<p class="muted" style="margin:6px 0 0;">Deployment defaults applied to new integrations. Edit individual integrations to override.</p></div></div>
<div class="card" style="padding:0; max-width:720px;">
<table class="data kv">
  <tr><th>allowedOrgs</th><td><code>{html.escape(orgs)}</code></td></tr>
  <tr><th>defaultAuthStrategy</th><td><code>{html.escape(DEFAULT_AUTH_STRATEGY)}</code></td></tr>
  <tr><th>defaultTeamName</th><td><code>{html.escape(DEFAULT_TEAM_NAME)}</code></td></tr>
  <tr><th>defaultScope</th><td><code>{html.escape(DEFAULT_SCOPE)}</code></td></tr>
  <tr><th>skipForks / skipArchived</th><td><code>{str(SKIP_FORKS).lower()} / {str(SKIP_ARCHIVED).lower()}</code></td></tr>
</table></div>
<p class="muted small" style="max-width:720px;">Read-only: these come from <code>ciWebhookReceiver.*</code> in values.yaml and only
apply when a CR is created. Change them there and redeploy - existing integrations are unaffected.</p>"""

    # ── Data endpoints (search palette, notifications bell, audit export) ──
    def _handle_data(self, path: str):
        identity = self._require_manager()
        if identity is None:
            return
        if path == "/manage/audit.csv":
            buf = io.StringIO()
            writer = csv.writer(buf)
            writer.writerow(["when", "who", "action", "target"])
            for e in read_audit():
                writer.writerow([e.get("at", ""), e.get("who", ""), e.get("action", ""), e.get("target", "")])
            body = buf.getvalue().encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header("Content-Disposition", 'attachment; filename="ci-onboarding-audit.csv"')
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/manage/directory.json":
            self._respond(200, json.dumps(list_org_directory()), content_type="application/json")
            return
        cis = list_ciintegrations()
        data = _search_items(cis) if path == "/manage/search.json" else _attention_items(cis)
        self._respond(200, json.dumps(data), content_type="application/json")

    # ── Webhook deliveries ──────────────────────────────────
    @staticmethod
    def _delivery_result(d: dict):
        """Maps a delivery's HTTP status and the receiver's own response text to a label."""
        code, text = d.get("status_code") or 0, d.get("response") or ""
        if code == 201 or text.startswith("created CIIntegration"):
            return "Created CR", "pill-green", False
        if "already exists, skipping" in text:
            return "Already onboarded", "pill-neutral", False
        for needle, label in (("ignored: fork", "Skipped: fork"), ("ignored: archived", "Skipped: archived"),
                              ("ignored: event", "Ignored event"), ("ignored: action", "Ignored action"),
                              ("ignored: owner", "Org not allowed")):
            if text.startswith(needle):
                return label, "pill-neutral", False
        if code == 401:
            return "Invalid signature", "pill-red", True
        if code == 503:
            return "App not configured", "pill-red", True
        if code >= 400 or code == 0:
            return f"Failed ({d.get('status') or code})", "pill-red", True
        return "OK", "pill-green", False

    def _page_webhooks(self, identity: str, query: dict) -> str:
        deliveries = list_webhook_deliveries()
        slug = (read_credential("slug") or "").strip()
        gh_link = (f'<a class="btn btn-outline" target="_blank" href="https://github.com/organizations/{html.escape(OWNER_ORG)}'
                   f'/settings/apps/{html.escape(slug)}/advanced"><i class="bi bi-github"></i>View on GitHub</a>') if slug else ""
        if deliveries is None:
            table = ('<div class="card"><p class="muted" style="margin:0;">Webhook deliveries can\'t be loaded - the GitHub App '
                     'isn\'t configured yet, or GitHub couldn\'t be reached.</p></div>')
        else:
            rows = []
            for d in deliveries:
                label, cls, failed = self._delivery_result(d)
                event = d.get("event", "") + (f".{d['action']}" if d.get("action") else "")
                redeliver = (f'<form method="post" action="/manage/webhooks/redeliver" style="display:inline;margin:0 0 0 6px;">'
                             f'<input type="hidden" name="id" value="{int(d["id"])}">'
                             f'<button class="btn btn-outline btn-sm" type="submit"><i class="bi bi-arrow-clockwise"></i>Redeliver</button></form>'
                             ) if failed else ""
                rows.append(f"""<tr>
  <td>{_when(d.get('delivered_at', ''))}</td>
  <td><code>{html.escape(event)}</code>{' <span class="muted small">(redelivery)</span>' if d.get('redelivery') else ''}</td>
  <td>{html.escape(d.get('subject') or '—')}</td>
  <td><span class="pill {cls}" title="{html.escape(d.get('response') or '')}">{html.escape(label)}</span>{redeliver}</td>
  <td class="muted">{html.escape(str(d.get('status_code') or '—'))}</td>
</tr>""")
            table = f"""<div class="card" style="padding:0;"><table class="data">
<thead><tr><th>Delivered</th><th>Event</th><th>Repo / org</th><th>Result</th><th>HTTP</th></tr></thead>
<tbody>{''.join(rows) or '<tr><td colspan="5" class="muted">GitHub has no deliveries on record for this App yet.</td></tr>'}</tbody>
</table></div>"""
        return f"""
<div class="page-head">
  <div><h1>Webhook deliveries</h1><p class="muted" style="margin:6px 0 0;">Events GitHub sent to <code>/github-webhook</code> and what the receiver did with them.</p></div>
  <div class="actions">{gh_link}</div>
</div>
{table}
<p class="muted small">From GitHub's own delivery log for this App - hover a result to see the receiver's exact response.</p>"""

    # ── Packages ────────────────────────────────────────────
    _PKG_STATUS = {
        "in-sync": ("pill-green", "Published, in sync"),
        "source-ahead": ("pill-amber", "Source ahead"),
        "source-only": ("pill-red", "Source only"),
        "registry-only": ("pill-amber", "Registry only"),
    }

    def _page_packages(self, identity: str, query: dict) -> str:
        ensure_package_scan()
        with _package_scan_lock:
            data, running = _package_scan["data"], _package_scan["running"]
            done, total = _package_scan["done"], _package_scan["total"]
        head = """<div class="page-head">
  <div><h1>Packages</h1><p class="muted" style="margin:6px 0 0;">Helm charts, container images and Python packages: what is published in the Forgejo registry and what the repos define in source.</p></div>
  <div class="actions"><form method="post" action="/manage/packages/scan" style="margin:0;"><button class="btn" type="submit"><i class="bi bi-arrow-repeat"></i>Scan now</button></form></div>
</div>"""
        if data is None:
            return head + f"""<meta http-equiv="refresh" content="3">
<div class="card"><p style="margin:0;"><b>First scan running</b></p>
<p class="muted small" style="margin:6px 0 0;">Checked {done} of {total or '...'} repos. This page refreshes by itself.</p></div>"""
        rows = data["rows"]
        counts = {t: [r for r in rows if r["type"] == t] for t in PACKAGE_TYPES}
        tiles = "".join(
            f'<div class="tile"><div class="tile-label">{label}</div><div class="tile-value">{len(counts[t])}</div>'
            f'<div class="tile-sub">{sum(1 for r in counts[t] if r["published"])} published · '
            f'{sum(1 for r in counts[t] if r["status"] == "source-only")} source only</div></div>'
            for t, label in PACKAGE_TYPES.items())
        registry_only = sum(1 for r in rows if r["status"] == "registry-only")
        tiles += (f'<div class="tile{" amber" if registry_only else ""}"><div class="tile-label">Registry only</div>'
                  f'<div class="tile-value">{registry_only}</div><div class="tile-sub">published, no source found</div></div>')
        want_type, want_status = query.get("type", ""), query.get("status", "")
        needle = query.get("q", "").strip().lower()
        shown = [r for r in rows
                 if (not want_type or r["type"] == want_type) and (not want_status or r["status"] == want_status)
                 and (not needle or needle in r["name"].lower() or needle in r["repo"].lower())]

        def opts(current, items):
            return "".join(f'<option value="{html.escape(v)}"{" selected" if v == current else ""}>{html.escape(l)}</option>' for v, l in items)
        type_opts = opts(want_type, [("", "All types")] + list(PACKAGE_TYPES.items()))
        status_opts = opts(want_status, [("", "Any status")] + [(k, v[1]) for k, v in self._PKG_STATUS.items()])
        body_rows = []
        for r in shown[:500]:
            cls, label = self._PKG_STATUS[r["status"]]
            repo = html.escape(r["repo"]) or '<span class="muted">unknown</span>'
            source = (f'<code>{html.escape(r["path"])}</code>' + (f'<div class="muted small">{html.escape(r["detail"])}</div>' if r["detail"] else "")
                      if r["source"] else '<span class="muted">no source found</span>')
            pub = f'<code>{html.escape(r["published_version"])}</code>' if r["published"] else '<span class="muted">not published</span>'
            src_v = f'<div class="muted small">source {html.escape(r["source_version"])}</div>' if r["source_version"] and r["status"] == "source-ahead" else ""
            detail_url = f'/manage/packages/detail?type={urllib.parse.quote(r["type"])}&name={urllib.parse.quote(r["name"], safe="")}'
            body_rows.append(f"""<tr><td><span class="pill">{html.escape(r["type"])}</span></td><td><a href="{detail_url}"><b>{html.escape(r["name"])}</b></a></td>
<td>{repo}</td><td>{source}</td><td>{pub}{src_v}</td><td class="muted">{r["versions"] or '—'}</td><td>{_when(r["updated"]) if r["updated"] else '—'}</td>
<td><span class="pill {cls}">{label}</span></td></tr>""")
        banners = ""
        for err, what in ((data["published_error"], "Published side"), (data["source_error"], "Source side")):
            if err:
                banners += f'<div class="card" style="border-left:3px solid #d97706;"><b>{what}:</b> {html.escape(err)}</div>'
        running_note = (f'<meta http-equiv="refresh" content="3"><p class="muted small">Rescanning: {done} of {total or "..."} repos.</p>'
                        if running else "")
        return head + f"""{banners}{running_note}
<div class="tiles">{tiles}</div>
<form method="get" action="/manage/packages" class="filters" style="margin:0 0 12px;">
  <input type="text" name="q" value="{html.escape(query.get('q', ''))}" placeholder="Filter by package or repo">
  <select name="type">{type_opts}</select><select name="status">{status_opts}</select>
  <button class="btn btn-outline" type="submit">Filter</button>
</form>
<div class="card" style="padding:0;"><table class="data">
<thead><tr><th>Type</th><th>Package</th><th>Repo</th><th>Defined in (source)</th><th>Published</th><th>Versions</th><th>Updated</th><th>Status</th></tr></thead>
<tbody>{''.join(body_rows) or '<tr><td colspan="8" class="muted">No packages match.</td></tr>'}</tbody></table></div>
<p class="muted small">{len(shown)} of {len(rows)} packages · {data["repos_scanned"]} repos scanned · last scan {_ago(data["finished"])}.
Matched by type and name. Source ahead means the version in the file differs from the latest published one. Container images have no version in source, so their name is taken from the Dockerfile's folder (or the repo name).</p>"""

    def _handle_package_detail(self):
        identity = self._require_manager()
        if identity is None:
            return
        q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).items()}
        with _package_scan_lock:
            data = _package_scan["data"]
        row = next((r for r in (data or {"rows": []})["rows"]
                    if r["type"] == q.get("type") and r["name"].lower() == q.get("name", "").lower()), None)
        if row is None:
            body = ('<div class="page-head"><h1>Package</h1></div><div class="card"><p style="margin:0;">That package isn\'t in the latest scan. '
                    '<a href="/manage/packages">Back to packages</a></p></div>')
            self._respond(404, _app_page("Package", "packages", identity, body), content_type="text/html")
            return
        body = self._render_package_detail(row)
        self._respond(200, _app_page(row["name"], "packages", identity, body), content_type="text/html")

    def _render_package_detail(self, row: dict) -> str:
        cls, status_label = self._PKG_STATUS[row["status"]]
        repo = row["repo"]
        repo_link = (f'<a href="https://github.com/{html.escape(repo)}" target="_blank" rel="noopener">{html.escape(repo)}</a>' if repo else "unknown")
        facts = "".join(f"<div><dt>{k}</dt><dd>{v}</dd></div>" for k, v in [
            ("Type", f'<span class="pill">{html.escape(row["type"])}</span>'),
            ("Repo", repo_link),
            ("Source file", f'<code>{html.escape(row["path"])}</code>' if row["path"] else '<span class="muted">none found</span>'),
            ("Status", f'<span class="pill {cls}">{status_label}</span>'),
            ("Published", f'<code>{html.escape(row["published_version"])}</code> · {row["versions"]} version(s)' if row["published"] else "not published"),
            ("Source version", f'<code>{html.escape(row["source_version"])}</code>' if row["source_version"] else "—"),
            ("Last published", _when(row["updated"]) if row["updated"] else "—"),
        ])
        head = f"""<a class="back" href="/manage/packages"><i class="bi bi-arrow-left"></i> Packages</a>
<div class="page-head"><div><h1>{html.escape(row["name"])}</h1></div></div>
<div class="card"><dl class="ess" style="--cols:4;">{facts}</dl></div>"""
        if not row["source"] or not repo:
            return head + ('<div class="card" style="margin-top:14px;"><p style="margin:0;">No source file was found for this package, so there is no structure '
                           'to show. It exists only in the registry.</p></div>')
        org, _, repo_name = repo.partition("/")
        directory = row["path"].rsplit("/", 1)[0] if "/" in row["path"] else ""
        join = lambda name: f"{directory}/{name}" if directory else name  # noqa: E731
        try:
            if row["type"] == "container":
                return head + self._detail_container(github_file_text(org, repo_name, row["path"]))
            if row["type"] == "helm":
                return head + self._detail_helm(github_file_text(org, repo_name, row["path"]),
                                                github_file_text(org, repo_name, join("Chart.lock")),
                                                github_file_text(org, repo_name, join("values.yaml")))
            return head + self._detail_python(row, github_file_text(org, repo_name, row["path"]))
        except Exception as e:  # noqa: BLE001 - show the reason instead of a blank page
            hint = " The GitHub App needs the `contents: read` permission." if "403" in str(e) else ""
            return head + f'<div class="card" style="margin-top:14px;border-left:3px solid var(--amber);">Could not read the source file: {html.escape(str(e))}.{hint}</div>'

    def _detail_container(self, text: str) -> str:
        info = parse_dockerfile(text)
        if not info["stages"]:
            return '<div class="card" style="margin-top:14px;"><p style="margin:0;">No FROM instruction found in this Dockerfile.</p></div>'
        meta_rows = "".join(f"<div><dt>{k}</dt><dd><code>{html.escape(v)}</code></dd></div>" for k, v in [
            ("Final base", info["stages"][-1]["base"]), ("Exposes", info["meta"].get("expose", "—")), ("User", info["meta"].get("user", "root (default)")),
            ("Workdir", info["meta"].get("workdir", "—")), ("Entrypoint", info["meta"].get("entrypoint", "—")), ("Cmd", info["meta"].get("cmd", "—")),
            ("Healthcheck", "yes" if "healthcheck" in info["meta"] else "no"), ("Layers (final / all stages)", f'{info["layers_final"]} / {info["layers_total"]}')])
        warn = ("".join(f'<li>{html.escape(w)}</li>' for w in info["warnings"]) or "")
        warn_html = (f'<div class="card" style="margin-top:14px;border-left:3px solid var(--amber);"><b>Worth a look</b><ul style="margin:6px 0 0;">{warn}</ul></div>' if warn else "")
        stage_tables = []
        for st in info["stages"]:
            rows = "".join(
                f'<tr><td class="muted">{i + 1}</td><td><code>{html.escape(s["inst"])}</code></td>'
                f'<td style="overflow-wrap:anywhere;"><code>{html.escape(s["args"][:240])}</code></td>'
                f'<td>{"<span class=\"pill pill-amber\">layer</span>" if s["layer"] else "<span class=\"muted small\">metadata</span>"}</td></tr>'
                for i, s in enumerate(st["steps"]))
            stage_tables.append(f"""<div class="card" style="margin-top:14px;padding:0;">
<div style="padding:12px 16px;border-bottom:1px solid var(--line);"><b>Stage {st["index"] + 1}{" · " + html.escape(st["name"]) if st["name"] else ""}</b>
<span class="muted small"> from <code>{html.escape(st["base"])}</code></span></div>
<table class="data"><thead><tr><th>#</th><th>Instruction</th><th>Arguments</th><th>Kind</th></tr></thead>
<tbody>{rows or '<tr><td colspan="4" class="muted">No instructions.</td></tr>'}</tbody></table></div>""")
        return f"""<div class="card" style="margin-top:14px;"><h3 style="margin-top:0;">Build stages</h3>{dockerfile_diagram_svg(info["stages"])}</div>
<div class="card" style="margin-top:14px;"><dl class="ess" style="--cols:4;">{meta_rows}</dl></div>{warn_html}{"".join(stage_tables)}
<p class="muted small">From the Dockerfile in the repo. RUN, COPY and ADD each create a layer; sizes aren't shown because they only exist in the built image.</p>"""

    def _detail_helm(self, chart_text: str, lock_text: str, values_text: str) -> str:
        chart = parse_helm_chart(chart_text, lock_text, values_text)
        meta = chart["meta"]
        facts = "".join(f"<div><dt>{k}</dt><dd>{v}</dd></div>" for k, v in [
            ("Chart version", f'<code>{html.escape(meta.get("version", "—"))}</code>'), ("App version", f'<code>{html.escape(meta.get("appVersion", "—"))}</code>'),
            ("Type", html.escape(meta.get("type", "application"))), ("Kubernetes", html.escape(meta.get("kubeVersion", "any"))),
            ("Description", html.escape(meta.get("description", "—"))), ("Maintainers", html.escape(", ".join(m.get("name", "") for m in chart["maintainers"]) or "—")),
            ("Keywords", html.escape(", ".join(chart["keywords"]) or "—")), ("Chart.lock", "present" if chart["has_lock"] else "missing")])
        diagram = dependency_diagram_svg(meta.get("name", "chart"), f'v{meta.get("version", "?")}', [
            (d.get("alias") or d.get("name", "?"), (d.get("repository", "") or "local").replace("https://", "").replace("oci://", "oci:// "),
             d.get("version", "")) for d in chart["deps"]])
        dep_rows = "".join(
            f'<tr><td><b>{html.escape(d.get("name", ""))}</b>{" <span class=\"muted small\">as " + html.escape(d["alias"]) + "</span>" if d.get("alias") else ""}</td>'
            f'<td><code>{html.escape(d.get("version", ""))}</code></td><td><code>{html.escape(d.get("resolved", "") or "—")}</code></td>'
            f'<td class="muted" style="overflow-wrap:anywhere;">{html.escape(d.get("repository", "") or "local")}</td><td class="muted">{html.escape(d.get("condition", "") or "—")}</td></tr>'
            for d in chart["deps"])
        dep_table = (f'<table class="data"><thead><tr><th>Dependency</th><th>Constraint</th><th>Locked</th><th>Repository</th><th>Condition</th></tr></thead>'
                     f'<tbody>{dep_rows}</tbody></table>') if chart["deps"] else '<p class="muted" style="margin:0;">This chart has no dependencies.</p>'
        key_rows = "".join(f'<tr><td><code>{html.escape(k)}</code></td><td class="muted"><code>{html.escape(v[:80])}</code></td></tr>' for k, v in chart["values_keys"])
        values_lines = chart["values"].splitlines()
        shown = "\n".join(values_lines[:600]) + (f"\n# ... {len(values_lines) - 600} more lines" if len(values_lines) > 600 else "")
        values_block = (f"""<div class="card" style="margin-top:14px;"><h3 style="margin-top:0;">Default values <span class="muted small">{len(chart["values_keys"])} top-level keys · {len(values_lines)} lines</span></h3>
<table class="data"><thead><tr><th>Key</th><th>Default</th></tr></thead><tbody>{key_rows}</tbody></table>
<details style="margin-top:12px;"><summary class="small" style="cursor:pointer;">Show the full values.yaml</summary>
<pre class="code" style="margin:8px 0 0;max-height:60vh;overflow:auto;white-space:pre;">{html.escape(shown)}</pre></details></div>"""
                        if values_lines else '<div class="card" style="margin-top:14px;"><p style="margin:0;">No values.yaml next to this Chart.yaml.</p></div>')
        return f"""<div class="card" style="margin-top:14px;"><dl class="ess" style="--cols:4;">{facts}</dl></div>
<div class="card" style="margin-top:14px;"><h3 style="margin-top:0;">Dependencies</h3>{diagram}<div style="margin-top:12px;">{dep_table}</div>
<p class="muted small" style="margin-bottom:0;">One level: the chart's direct dependencies, with the version Chart.lock resolved.</p></div>{values_block}"""

    def _detail_python(self, row: dict, text: str) -> str:
        proj = parse_python_project(text, row["path"])
        facts = "".join(f"<div><dt>{k}</dt><dd>{v}</dd></div>" for k, v in [
            ("Requires Python", f'<code>{html.escape(proj["requires_python"] or "—")}</code>'), ("License", html.escape(proj["license"] or "—")),
            ("Authors", html.escape(", ".join(proj["authors"]) or "—")), ("Build backend", f'<code>{html.escape(proj["backend"] or "—")}</code>'),
            ("Description", html.escape(proj["description"] or "—")), ("Defined in", html.escape(proj["format"])),
            ("Classifiers", str(proj["classifiers"])), ("Build requires", html.escape(", ".join(proj["build_requires"]) or "—"))])

        def dep_cells(d):
            extra = f'[{d["extras"]}]' if d["extras"] else ""
            return (f'<tr><td><b>{html.escape(d["name"])}</b><span class="muted">{html.escape(extra)}</span></td><td><code>{html.escape(d["spec"] or "any")}</code></td>'
                    f'<td class="muted">{html.escape(d["marker"] or "—")}</td></tr>')
        diagram = dependency_diagram_svg(proj["name"] or row["name"], f'v{proj["version"] or "?"}',
                                         [(d["name"], d["marker"] or "runtime", d["spec"]) for d in proj["deps"]])
        dep_table = (f'<table class="data"><thead><tr><th>Dependency</th><th>Constraint</th><th>Marker</th></tr></thead><tbody>{"".join(dep_cells(d) for d in proj["deps"])}</tbody></table>'
                     if proj["deps"] else '<p class="muted" style="margin:0;">No runtime dependencies.</p>')
        optional = "".join(
            f'<h4 style="margin:14px 0 6px;">extra: {html.escape(g)}</h4><table class="data"><thead><tr><th>Dependency</th><th>Constraint</th><th>Marker</th></tr></thead>'
            f'<tbody>{"".join(dep_cells(d) for d in ds)}</tbody></table>' for g, ds in proj["optional"].items())
        scripts = ("<h3>Entry points</h3><table class=\"data\"><thead><tr><th>Command</th><th>Target</th></tr></thead><tbody>"
                   + "".join(f'<tr><td><code>{html.escape(k)}</code></td><td><code>{html.escape(v)}</code></td></tr>' for k, v in proj["scripts"].items())
                   + "</tbody></table>") if proj["scripts"] else ""
        files_html = ""
        if row["published"]:
            files, err = fetch_package_files("pypi", row["name"], row["published_version"])
            if files:
                def file_row(f):
                    info = parse_wheel_filename(f.get("name", ""))
                    tags = (f'{info["python"]} · {info["abi"]} · {info["platform"]}' + (' <span class="pill pill-green">pure python</span>' if info["pure"] else "")
                            if info["kind"] == "wheel" else info["kind"])
                    return (f'<tr><td><code>{html.escape(f.get("name", ""))}</code></td><td>{tags}</td>'
                            f'<td class="muted">{int(f.get("size", 0)) / 1024:.0f} KB</td><td class="muted"><code>{html.escape((f.get("sha256") or f.get("md5") or "")[:16])}</code></td></tr>')
                files_html = (f'<div class="card" style="margin-top:14px;padding:0;"><div style="padding:12px 16px;border-bottom:1px solid var(--line);"><b>Published files</b> '
                              f'<span class="muted small">version {html.escape(row["published_version"])}</span></div><table class="data"><thead><tr><th>File</th><th>Python · ABI · platform</th><th>Size</th><th>Checksum</th></tr></thead>'
                              f'<tbody>{"".join(file_row(f) for f in files)}</tbody></table></div>')
            else:
                files_html = (f'<div class="card" style="margin-top:14px;border-left:3px solid var(--amber);">Published files (wheel and sdist details) unavailable: '
                              f'{html.escape(err or "none listed")}</div>')
        return f"""<div class="card" style="margin-top:14px;"><dl class="ess" style="--cols:4;">{facts}</dl></div>
<div class="card" style="margin-top:14px;"><h3 style="margin-top:0;">Dependencies</h3>{diagram}<div style="margin-top:12px;">{dep_table}</div>{optional}{scripts}</div>{files_html}"""

    def _handle_packages_scan(self):
        identity = self._require_manager()
        if identity is None:
            return
        ensure_package_scan(force=True)
        append_audit(identity, "Started package scan", "")
        # Redirect (POST/redirect/GET): rendering the page here would leave the browser on
        # /manage/packages/scan, and the page's auto-refresh would GET that address -> 404.
        self.send_response(303)
        self.send_header("Location", "/manage/packages")
        self.send_header("Content-Length", "0")
        self.end_headers()

    # ── Audit log ───────────────────────────────────────────
    def _page_audit(self, identity: str, query: dict) -> str:
        entries = read_audit()
        rows = "".join(
            f"""<tr><td>{_when(e.get('at', ''))}</td><td><code>{html.escape(e.get('who', ''))}</code></td>
<td><b style="color:var(--ink)">{html.escape(e.get('action', ''))}</b></td><td>{html.escape(e.get('target', ''))}</td></tr>"""
            for e in entries[:200]
        )
        return f"""
<div class="page-head">
  <div><h1>Audit log</h1><p class="muted" style="margin:6px 0 0;">Changes made through this portal.</p></div>
  <div class="actions"><a class="btn btn-outline" href="/manage/audit.csv"><i class="bi bi-download"></i>Export CSV</a></div>
</div>
<div class="card" style="padding:0;"><table class="data">
<thead><tr><th>When</th><th>Who</th><th>Action</th><th>Target</th></tr></thead>
<tbody>{rows or '<tr><td colspan="4" class="muted">No changes recorded yet - entries appear here from the first change made through the portal.</td></tr>'}</tbody>
</table></div>
<p class="muted small">Keeps the latest {AUDIT_MAX_ENTRIES} entries.</p>"""

    # ── POST: delete (real revoke) and webhook redelivery ───
    def _handle_account_delete(self):
        identity = self._require_manager()
        if identity is None:
            return
        params = self._read_form()
        ns, name = params.get("ns", "").strip(), params.get("name", "").strip()
        if params.get("confirm", "").strip() != name or not name:
            self._render_account(ns, name, "overview", flash="the typed name didn't match - nothing deleted.")
            return
        try:
            request_ci_deletion(ns, name, identity)
            append_audit(identity, "Requested deletion", name)
            flash = (f"deletion of {name!r} requested - the reconciler removes the bot from its teams, disables it, "
                     "deletes its Keycloak client and then the CR on its next run (every few minutes).")
        except Exception as e:  # noqa: BLE001 - admin page, must still render
            flash = f"failed to request deletion of {name!r}: {e}"
        self._show("integrations", flash=flash)

    def _handle_webhook_redeliver(self):
        identity = self._require_manager()
        if identity is None:
            return
        delivery_id = self._read_form().get("id", "").strip()
        try:
            redeliver_webhook(delivery_id)
            append_audit(identity, "Redelivered webhook", f"delivery {delivery_id}")
            flash = f"asked GitHub to redeliver delivery {delivery_id} - it shows up at the top of this list as a redelivery shortly."
        except Exception as e:  # noqa: BLE001
            flash = f"redelivery of {delivery_id} failed: {e}"
        self._show("webhooks", flash=flash)

    def do_POST(self):
        if self.path == "/setup/import":
            self._handle_setup_import()
            return
        if self.path == "/manage/reprovision":
            self._handle_reprovision()
            return
        if self.path == "/manage/accounts/edit":
            self._handle_account_edit()
            return
        if self.path == "/manage/accounts/add-repo":
            self._handle_account_add_repo()
            return
        if self.path == "/manage/accounts/delete":
            self._handle_account_delete()
            return
        if self.path == "/manage/webhooks/redeliver":
            self._handle_webhook_redeliver()
            return
        if self.path == "/manage/packages/scan":
            self._handle_packages_scan()
            return
        if self.path == "/manage/activity/delete":
            self._handle_activity_delete(clear_all=False)
            return
        if self.path == "/manage/activity/clear":
            self._handle_activity_delete(clear_all=True)
            return
        if self.path == "/manage/accounts/grant-access":
            self._handle_account_grant_access()
            return
        if self.path == "/manage/managers/add":
            self._handle_manager_add()
            return
        if self.path == "/manage/managers/remove":
            self._handle_manager_remove()
            return
        if self.path == "/manage/managers/sync-owners":
            self._handle_manager_sync_owners()
            return
        if self.path == "/manage/app/remove":
            self._handle_app_remove()
            return
        if self.path != "/github-webhook":
            self._respond(404, "not found")
            return

        if not github_app_configured():
            self._respond(503, "GitHub App not configured yet - visit /setup first")
            return

        length = int(self.headers.get("Content-Length", "0"))
        raw_body = self.rfile.read(length)

        webhook_secret = (read_credential("webhook_secret") or "").strip().encode()
        signature = self.headers.get("X-Hub-Signature-256", "")
        expected = "sha256=" + hmac.new(webhook_secret, raw_body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(signature, expected):
            self._respond(401, "invalid signature")
            return

        event = self.headers.get("X-GitHub-Event", "")
        if event != "repository":
            self._respond(200, f"ignored: event={event!r}, only 'repository' is handled")
            return

        try:
            payload = json.loads(raw_body)
        except json.JSONDecodeError:
            self._respond(400, "invalid JSON body")
            return

        action = payload.get("action")
        if action != "created":
            self._respond(200, f"ignored: action={action!r}, only 'created' is handled")
            return

        repo = payload.get("repository", {})
        owner_login = repo.get("owner", {}).get("login", "")
        if owner_login not in ALLOWED_ORGS:
            self._respond(200, f"ignored: owner {owner_login!r} not in ALLOWED_ORGS {sorted(ALLOWED_ORGS)}")
            return
        if SKIP_FORKS and repo.get("fork"):
            self._respond(200, "ignored: fork")
            return
        if SKIP_ARCHIVED and repo.get("archived"):
            self._respond(200, "ignored: archived")
            return

        repo_name = repo.get("name", "")
        try:
            created, message = provision_repo(owner_login, repo_name)
            self._respond(201 if created else 200, message)
        except Exception as e:  # noqa: BLE001 - must always answer GitHub, never hang/crash
            self._respond(500, f"failed: {e}")

    def _read_form(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        raw_body = self.rfile.read(length).decode()
        return dict(
            (k, urllib.parse.unquote_plus(v))
            for k, v in (p.split("=", 1) for p in raw_body.split("&") if "=" in p)
        )

    def _read_form_multi(self, key: str) -> list:
        """All values for a repeated form field (e.g. several checked checkboxes sharing one
        `name`) - _read_form() above is last-value-wins for a duplicate key, which silently
        drops everything but the last checkbox checked, so this is a separate helper rather
        than a change to that one's existing single-value callers."""
        length = int(self.headers.get("Content-Length", "0"))
        raw_body = self.rfile.read(length).decode()
        return urllib.parse.parse_qs(raw_body).get(key, [])

    def _handle_manager_add(self):
        identity = self._require_manager()
        if identity is None:
            return
        params = self._read_form()
        raw = params.get("identity", "").strip()
        is_team = params.get("is_team") == "1"
        if not raw:
            self._show("managers", flash="identity is required - nothing done.")
            return
        if is_team:
            if "/" not in raw:
                self._show("managers", flash=f"{raw!r} doesn't look like org/team-slug - nothing done.")
                return
            entry = TEAM_MANAGER_PREFIX + raw
        else:
            entry = raw.lower()
        managers = read_managers() or []
        if entry in managers:
            self._show("managers", flash=f"{raw!r} is already a manager - nothing done.")
            return
        write_managers([*managers, entry])
        append_audit(identity, "Added manager", entry)
        self._show("managers", flash=f"added {'team ' if is_team else ''}{raw!r} as a manager.")

    def _handle_manager_sync_owners(self):
        identity = self._require_manager()
        if identity is None:
            return
        managers = set(read_managers() or [])
        before = len(managers)
        for org in sorted(ALLOWED_ORGS):
            managers.update(login.lower() for login in list_org_owners(org))
        write_managers(sorted(managers))
        added = len(managers) - before
        append_audit(identity, "Synced org owners", f"{added} manager(s) added")
        self._show("managers", flash=(
            f"added {added} org owner(s) as managers." if added
            else "no new org owners found - either everyone's already a manager, or the App's "
                 "members:read permission hasn't been approved yet (see /setup)."
        ))

    def _handle_manager_remove(self):
        actor = self._require_manager()
        if actor is None:
            return
        identity = self._read_form().get("identity", "").strip()
        managers = read_managers() or []
        if len(managers) <= 1:
            self._show("managers", flash="at least one manager must remain - nothing done.")
            return
        # Case-insensitive: person entries are stored lowercased, but team entries keep the
        # org/team case they were added with (team:ITlusions/platform).
        remaining = [m for m in managers if m.lower() != identity.lower()]
        if len(remaining) == len(managers):
            self._show("managers", flash=f"{identity!r} is not a manager - nothing done.")
            return
        write_managers(remaining)
        append_audit(actor, "Removed manager", identity)
        self._show("managers", flash=f"removed {identity!r} as a manager.")

    def _handle_app_remove(self):
        identity = self._require_manager()
        if identity is None:
            return
        # Deletes ONLY the credentials Secret - this is a local "forget the reference" reset
        # so /setup can create and configure a fresh App for repeat install/uninstall testing,
        # nothing more. Deliberately does NOT touch CIIntegration CRs (provisioned repo access
        # is independent, real infrastructure state - not test scaffolding to reset alongside
        # the App) and does NOT call the GitHub API at all, so the actual App/installation on
        # GitHub's side is untouched - retiring that for real is a separate, manual step on
        # github.com, same as App creation itself requires a human click there.
        append_audit(identity, "Removed App configuration", CREDENTIALS_SECRET_NAME)
        kubectl("delete", "secret", CREDENTIALS_SECRET_NAME, "-n", RELEASE_NAMESPACE, "--ignore-not-found", check=False)
        self._show("overview", flash="removed the App's stored credentials - /setup can configure a new App now. CIIntegration CRs were not touched.")

    def _handle_account_detail(self):
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        self._render_account(
            query.get("ns", [""])[0], query.get("name", [""])[0], query.get("tab", ["overview"])[0],
        )

    _ACCOUNT_TABS = [
        ("overview", "Overview", "bi-info-circle"),
        ("edit", "Edit access", "bi-pencil-square"),
        ("repo", "Repo access", "bi-folder2"),
        ("diagnose", "Diagnose and test", "bi-activity"),
    ]

    def _render_account(self, ns: str, name: str, tab: str = "overview", flash: str = ""):
        """Integration detail: list of every integration / this one's tab menu / tab content.
        Tabs are real sub-pages (?tab=), not anchors into one long page."""
        identity = self._require_manager()
        if identity is None:
            return
        cr = get_ciintegration(ns, name)
        if cr is None:
            self._respond(404, f"CIIntegration {name!r} not found in namespace {ns!r}")
            return
        if tab not in {t[0] for t in self._ACCOUNT_TABS}:
            tab = "overview"
        spec, status = cr.get("spec", {}), cr.get("status", {})
        phase = status.get("phase", "")
        repo_names = spec.get("repoNames") or []
        current_repos = repo_names or ([spec.get("repoName")] if spec.get("repoName") else [])

        tabs_html = "".join(
            f'<a class="tab{" active" if key == tab else ""}" href="{_account_url(ns, name, key)}"><i class="bi {icon}"></i>{label}</a>'
            for key, label, icon in self._ACCOUNT_TABS
        )
        body = {
            "overview": self._tab_overview,
            "edit": self._tab_edit,
            "repo": self._tab_repo,
            "diagnose": self._tab_diagnose,
        }[tab](ns, name, spec, status, current_repos)

        repo_label = _ci_repo_label({"repoOrg": spec.get("repoOrg", ""), "repoName": spec.get("repoName"),
                                     "repoNames": spec.get("repoNames")})
        provider = spec.get("repoProvider", "github")
        provider_icon = {"github": "bi-github", "gitlab": "bi-gitlab"}.get(provider, "bi-git")
        # "Open repo" only when it points at exactly one real repo - a multi-repo or org-wide
        # identity has no single page to open.
        open_repo = ""
        if spec.get("repoName") and provider in ("github", "forgejo"):
            base = "https://github.com" if provider == "github" else HOMEPAGE_URL.rstrip("/")
            open_repo = (f'<a class="btn btn-outline" href="{html.escape(base)}/{urllib.parse.quote(spec.get("repoOrg", ""))}/'
                         f'{urllib.parse.quote(spec["repoName"])}" target="_blank"><i class="bi bi-box-arrow-up-right"></i>Open repo</a>')

        annotations = cr.get("metadata", {}).get("annotations") or {}
        pending_delete = annotations.get(DELETE_ANNOTATION) == "true"
        if pending_delete:
            delete_btn = ""
            pending_html = (f'<div class="banner wait"><i class="bi bi-trash3"></i><div><b>Deletion pending</b> &middot; requested by '
                            f'{html.escape(annotations.get("ci.itl.io/delete-requested-by", "?"))} '
                            f'{_ago(annotations.get("ci.itl.io/delete-requested-at", ""))}. The reconciler revokes this '
                            f'identity\'s access and removes it on its next run.</div></div>')
        else:
            delete_btn = '<button class="btn btn-outline" type="button" data-open="deleteCi" style="color:var(--red);"><i class="bi bi-trash3"></i>Delete</button>'
            pending_html = ""
        delete_modal = "" if pending_delete else _modal("deleteCi", f"Delete {name}", f"""
<p class="danger-note">This revokes the identity's CI access for real: on its next run the reconciler removes
<code>{html.escape(spec.get('forgejoUsername', ''))}</code> from its Forgejo teams, disables its login
{"and deletes its Keycloak client " if spec.get("authStrategy") in ("client-secret", "signed-jwt") else ""}before
deleting this CIIntegration. Pipelines using it stop being able to publish or pull.</p>
<input type="hidden" name="ns" value="{html.escape(ns)}"><input type="hidden" name="name" value="{html.escape(name)}">
<label class="field" style="margin-top:12px;"><span>Type <b style="color:var(--ink)">{html.escape(name)}</b> to confirm</span>
  <input type="text" name="confirm" autocomplete="off" data-confirm="{html.escape(name)}" data-confirm-button="deleteCiBtn"></label>""",
            '<button class="btn btn-ghost" type="button" data-close>Cancel</button>'
            '<button class="btn btn-danger" type="submit" id="deleteCiBtn">Delete integration</button>',
            action="/manage/accounts/delete")

        content = f"""
<a class="back" href="/manage/integrations"><i class="bi bi-arrow-left"></i> Integrations</a>
<div class="detail-head">
  <div>
    <h1>{html.escape(name)} {_phase_pill(phase)}</h1>
    <div class="detail-sub"><i class="bi {provider_icon}"></i>{html.escape(repo_label)}</div>
  </div>
  <div class="actions" style="margin-top:6px;">{open_repo}{delete_btn}</div>
</div>
<nav class="tabs">{tabs_html}</nav>
<div class="tab-body">{pending_html}{body}</div>
{delete_modal}"""
        self._respond(200, _app_page(name, "integrations", identity, content, flash=flash), content_type="text/html")

    def _tab_overview(self, ns, name, spec, status, current_repos) -> str:
        access = spec.get("accessLevel", "write")
        team = (f"per-repo team · {access}" if current_repos
                else f"{spec.get('teamName') or DEFAULT_TEAM_NAME} · org-wide")
        repo = _ci_repo_label({"repoOrg": spec.get("repoOrg", ""), "repoName": spec.get("repoName"),
                               "repoNames": spec.get("repoNames")})
        read_aud = status.get("readAudience", "")
        phase = status.get("phase") or ""
        message = status.get("message") or ""
        if phase == "Failed":
            banner = f'<div class="banner bad"><i class="bi bi-x-circle-fill"></i><div><b>Failed</b> &middot; {html.escape(message or "the last reconcile failed")}</div></div>'
        elif phase == "Ready":
            banner = '<div class="banner good"><i class="bi bi-check-circle-fill"></i><div><b>Ready</b> &middot; every provisioning step succeeded on the last reconcile.</div></div>'
        else:
            banner = '<div class="banner wait"><i class="bi bi-hourglass-split"></i><div><b>Pending</b> &middot; waiting for the reconciler to pick this integration up.</div></div>'
        log = (f"""<details class="d-section"><summary class="small" style="cursor:pointer;">Last reconcile output</summary>
<p class="small" style="white-space:pre-wrap; margin:8px 0 0;">{html.escape(message)}</p></details>""" if message and phase != "Failed" else "")
        return f"""
{banner}
<dl class="ess" style="--cols:4; margin:0;">
  <div><dt>Phase</dt><dd>{html.escape(phase or 'Pending')}</dd></div>
  <div><dt>Repo</dt><dd>{html.escape(repo)}</dd></div>
  <div><dt>Client ID</dt><dd>{html.escape(spec.get('clientId', ''))}</dd></div>
  <div><dt>Auth strategy</dt><dd>{html.escape(spec.get('authStrategy', ''))}</dd></div>
  <div><dt>Audience</dt><dd>{html.escape(status.get('audience') or '—')}</dd></div>
  <div><dt>Team / access</dt><dd>{html.escape(team)}</dd></div>
  <div><dt>Scope</dt><dd>{html.escape(spec.get('scope', ''))}</dd></div>
  <div><dt>Last reconcile</dt><dd>{_when(status.get('lastReconcileTime', ''))}</dd></div>
  <div><dt>Bot user</dt><dd>{html.escape(spec.get('forgejoUsername', ''))}</dd></div>
  {f'<div><dt>Read audience</dt><dd>{html.escape(read_aud)}</dd></div>' if read_aud else ''}
</dl>
{log}
<p class="muted small d-section">Bot user, client ID and target repo are fixed at creation - re-pointing them here would
leave the reconciler's Authorized Integration half-migrated. To move an identity to another repo, re-provision a new one.</p>"""

    def _tab_edit(self, ns, name, spec, status, current_repos) -> str:
        is_oidc = spec.get("authStrategy") in ("github-oidc", "forgejo-oidc")
        strategy_opts = "".join(
            f'<option value="{s}"{" selected" if spec.get("authStrategy") == s else ""}>{s}</option>'
            for s in ["client-secret", "signed-jwt", "github-oidc", "forgejo-oidc"]
        )
        access = spec.get("accessLevel", "write")
        def checked(key):
            return " checked" if spec.get(key) else ""
        return f"""
<p class="muted small" style="margin-top:0;">Patches this CR's spec only. The <code>ci-integration-reconciler</code> CronJob applies it on its next run.</p>
<form method="post" action="/manage/accounts/edit">
  <input type="hidden" name="ns" value="{html.escape(ns)}">
  <input type="hidden" name="name" value="{html.escape(name)}">
  <div class="form-grid-4">
    <label class="field">authStrategy<select name="authStrategy">{strategy_opts}</select></label>
    <label class="field">accessLevel<select name="accessLevel">
      <option value="write"{" selected" if access == "write" else ""}>write</option>
      <option value="read"{" selected" if access == "read" else ""}>read</option></select></label>
    <label class="field" title="Only used by org-wide integrations">teamName
      <input type="text" name="teamName" value="{html.escape(spec.get('teamName', ''))}"></label>
    <label class="field">scope<input type="text" name="scope" value="{html.escape(spec.get('scope', ''))}"></label>
  </div>
  <div class="inline-form" style="margin:14px 0;">
    <label class="check"><input type="checkbox" name="configureGithub"{checked("configureGithub")}> configureGithub</label>
    <label class="check"><input type="checkbox" name="configureForgejo"{checked("configureForgejo")}> configureForgejo</label>
    {f'<label class="check"><input type="checkbox" name="skipReadAccess"{checked("skipReadAccess")}> skipReadAccess</label>' if is_oidc else ''}
  </div>
  <button class="btn" type="submit">Save &mdash; applies on next reconcile</button>
</form>"""

    def _tab_repo(self, ns, name, spec, status, current_repos) -> str:
        """Which identities cover this integration's repo(s) - this one included - plus the two
        ways to change that: widen THIS identity to another repo, or grant ANOTHER existing
        identity access to one of this one's repos. Both reuse the same repoNames-folding rule
        (github-oidc/forgejo-oidc only); actual Forgejo access comes from accessLevel and the
        reconciler's per-repo teams."""
        is_oidc = spec.get("authStrategy") in ("github-oidc", "forgejo-oidc")
        repo_org = spec.get("repoOrg", "")
        all_cis = list_ciintegrations()
        rows = []
        for repo in current_repos:
            for ci in all_cis:
                if ci["repoName"] == repo or repo in ci["repoNames"]:
                    is_self = (ci["namespace"], ci["name"]) == (ns, name)
                    level = ci.get("accessLevel", "write")
                    if is_self:
                        who = f'<b>{html.escape(ci["name"])}</b> <span class="muted small">(this)</span>'
                    else:
                        who = f'<a href="{_account_url(ci["namespace"], ci["name"], "repo")}">{html.escape(ci["name"])}</a>'
                    level_cls = "pill-green" if level == "write" else "pill-neutral"
                    rows.append(
                        f'<tr><td>{html.escape(repo)}</td><td>{who}</td>'
                        f'<td><code>{html.escape(ci["authStrategy"])}</code></td>'
                        f'<td><span class="pill {level_cls}">{html.escape(level)}</span></td></tr>'
                    )
        table = (f"""<div class="card" style="padding:0;"><table class="data">
<thead><tr><th>Repo</th><th>Identity</th><th>Auth strategy</th><th>Access level</th></tr></thead>
<tbody>{"".join(rows)}</tbody></table></div>""" if rows else
                 '<p class="muted">Org-wide identity - it covers every repo under its org, so there is no per-repo list.</p>')

        grantable = [ci for ci in all_cis if (ci["namespace"], ci["name"]) != (ns, name)
                     and ci["authStrategy"] in ("github-oidc", "forgejo-oidc")]
        can_grant = bool(current_repos and grantable)
        grant_btn = ('<button class="btn btn-outline" type="button" data-open="grantIdentity"><i class="bi bi-person-plus"></i>Grant identity</button>'
                     if can_grant else "")
        if is_oidc:
            widen = f"""<form class="inline-form" method="post" action="/manage/accounts/add-repo">
  <input type="hidden" name="ns" value="{html.escape(ns)}"><input type="hidden" name="name" value="{html.escape(name)}">
  <input type="text" name="repo" placeholder="another repo name in {html.escape(repo_org)}" required>
  <button class="btn" type="submit">Add repo</button>{grant_btn}
</form>
<p class="muted small"><b>Add repo</b> lets this identity publish from another repo. <b>Grant identity</b> lets another
existing identity use one of this identity's repos.</p>"""
        else:
            widen = (f'<div class="inline-form">{grant_btn}</div><p class="muted small"><code>{html.escape(spec.get("authStrategy", ""))}</code> '
                     'uses one dedicated Keycloak client per repo, so this identity cannot cover a second repo. Switch it to '
                     'github-oidc/forgejo-oidc under <b>Edit access</b>, or re-provision a separate identity for the other repo.</p>')
        grant_modal = ""
        if can_grant:
            repo_opts = "".join(f'<option value="{html.escape(r)}">{html.escape(r)}</option>' for r in current_repos)
            ident_opts = "".join(
                f'<option value="{html.escape(ci["namespace"])}|{html.escape(ci["name"])}">{html.escape(ci["name"])}</option>'
                for ci in sorted(grantable, key=lambda c: c["name"])
            )
            grant_modal = _modal("grantIdentity", "Grant identity access", f"""
<input type="hidden" name="ns" value="{html.escape(ns)}"><input type="hidden" name="name" value="{html.escape(name)}">
<div class="form-grid">
  <label class="field" style="grid-column:1 / -1;">Identity<select name="target">{ident_opts}</select></label>
  <label class="field">Repo<select name="repo">{repo_opts}</select></label>
  <label class="field">Access level<select name="accessLevel"><option value="write">write</option><option value="read">read</option></select></label>
</div>
<p class="muted small" style="margin-bottom:0;">Only github-oidc/forgejo-oidc identities can be granted a second repo.</p>""",
                '<button class="btn btn-ghost" type="button" data-close>Cancel</button><button class="btn" type="submit">Grant access</button>',
                action="/manage/accounts/grant-access")

        return f"""
{table}
<div class="d-section">{widen}</div>
{grant_modal}"""

    def _tab_diagnose(self, ns, name, spec, status, current_repos) -> str:
        message = status.get("message") or ""
        phase = status.get("phase") or "Pending"
        checks = [
            (phase == "Ready", "CR phase", phase),
            (bool(status.get("audience")), "Authorized Integration audience set", status.get("audience") or "missing"),
        ]
        team_match = re.search(r"member of (\S+)", message)
        checks.append((bool(team_match), "Bot is on its Forgejo team",
                       team_match.group(1) if team_match else "not confirmed by last reconcile"))
        if current_repos:
            repo_missing = "doesn't exist on Forgejo yet" in message
            checks.append((not repo_missing, "Repo attached to its per-repo team",
                           "repo not on Forgejo yet" if repo_missing else "attached"))
        if spec.get("repoProvider") == "github":
            installed = app_installed_on(spec.get("repoOrg", ""))
            checks.append((installed, "GitHub App installed on repo org",
                           spec.get("repoOrg", "") if installed else "not installed" if installed is False else "unknown"))
        rows = "".join(
            f'<div class="check-row"><i class="bi {"bi-check-circle-fill ok" if ok else "bi-x-circle-fill bad" if ok is False else "bi-question-circle warn"}"></i>'
            f'<span class="c-label">{html.escape(label)}</span><span class="c-value">{html.escape(str(value))}</span></div>'
            for ok, label, value in checks
        )
        return f"""
<div class="checks" style="max-width:760px;">{rows}</div>
<div class="d-section" style="max-width:760px;"><h3>Test workflow</h3>{self._diagnostics_html(spec, status)}</div>"""

    def _diagnostics_html(self, spec: dict, status: dict) -> str:
        strategy = spec.get("authStrategy", "")
        if strategy not in ("github-oidc", "forgejo-oidc"):
            return (
                f'<p class="muted">No automated push/pull test for <code>{html.escape(strategy)}</code> '
                "yet - its credential is a real, stored Keycloak client secret (not something this "
                "page should ever display or borrow), so testing it today means the same manual "
                f"<code>itlc get-token</code> + <code>docker</code>/<code>helm</code> steps documented "
                "in <code>docs/1-ci-integrations/1.10-publishing-artifacts.md</code>, run by hand.</p>"
            )
        if status.get("phase") != "Ready":
            return (
                '<p class="muted">Not <code>Ready</code> yet (see Phase/Message above) - nothing '
                "to test until the reconciler finishes provisioning this identity.</p>"
            )
        audience = status.get("audience", "")
        read_audience = status.get("readAudience", "")
        bot = spec.get("forgejoUsername", "")
        repo_org = spec.get("repoOrg", "")
        repo_name = spec.get("repoName", "")
        client_id = spec.get("clientId", "")
        forgejo_host = HOMEPAGE_URL.replace("https://", "").replace("http://", "")
        is_github = strategy == "github-oidc"
        # No credential exists anywhere to extract and reuse here - that's the whole point of
        # github-oidc/forgejo-oidc (confirmed in reconcile_ci_integrations.py: "no Keycloak
        # client at all ... no stored secret of any kind"). GitHub/Forgejo mint the real token
        # fresh, in-flight, ONLY inside a genuine Actions run for this exact repo - nothing
        # this receiver runs, in this cluster, can forge that. So the only honest "diagnose and
        # test" is a ready-to-run workflow using this account's REAL audience values, not a
        # button that pretends to do it from here. Each push/pull step times itself and prints
        # a summary line - visible directly in the real run's own logs, same idea
        # list_recent_reconciler_runs() already gives for the CRD reconciler's own Job logs.
        #
        # Built via plain placeholder substitution, not an f-string/%-format - GitHub Actions'
        # own ${{ }} expression syntax collides with both of those escaping schemes at once,
        # which is exactly what went wrong the first time this was written.
        read_login_step = (
            'echo "${{ steps.idtoken_read.outputs.token }}" | docker login __HOST__ -u x --password-stdin'
            if read_audience else "# no read:package companion audience on this account - reusing the write token to pull"
        )
        pull_timing_suffix = ' (token acquisition: ${{ steps.idtoken_read.outputs.token_ms }}ms)' if read_audience else ""
        read_id_token_step = """
      - name: Get OIDC token (read)
        id: idtoken_read
        run: |
          T0=$(date +%s.%N)
          TOKEN=$(curl -sf -H "Authorization: bearer $ACTIONS_ID_TOKEN_REQUEST_TOKEN" \\
            "$ACTIONS_ID_TOKEN_REQUEST_URL&audience=__READ_AUDIENCE__" | jq -r .value)
          T1=$(date +%s.%N)
          echo "token_ms=$(echo "($T1 - $T0) * 1000" | bc)" >> "$GITHUB_OUTPUT"
          echo "::add-mask::$TOKEN"
          echo "token=$TOKEN" >> "$GITHUB_OUTPUT"
""" if read_audience else ""
        workflow_template = """name: diagnose-__CLIENT_ID__
on: workflow_dispatch
permissions:
  id-token: write
  contents: read
jobs:
  diagnose:
    runs-on: ubuntu-latest
    steps:
      - name: Get OIDC token (write)
        id: idtoken_write
        run: |
          T0=$(date +%s.%N)
          TOKEN=$(curl -sf -H "Authorization: bearer $ACTIONS_ID_TOKEN_REQUEST_TOKEN" \\
            "$ACTIONS_ID_TOKEN_REQUEST_URL&audience=__WRITE_AUDIENCE__" | jq -r .value)
          T1=$(date +%s.%N)
          echo "token_ms=$(echo "($T1 - $T0) * 1000" | bc)" >> "$GITHUB_OUTPUT"
          echo "::add-mask::$TOKEN"
          echo "token=$TOKEN" >> "$GITHUB_OUTPUT"
__READ_ID_TOKEN_STEP__
      - name: Push a trivial image (timed)
        run: |
          T0=$(date +%s.%N)
          echo 'print("hello from __REPO_ORG__/__REPO_NAME__ diagnostics")' > hello.py
          printf 'FROM python:3.12-slim\\nCOPY hello.py /hello.py\\nCMD ["python","/hello.py"]\\n' > Dockerfile
          docker build -t __HOST__/__BOT__/diagnose-test:latest .
          echo "${{ steps.idtoken_write.outputs.token }}" | docker login __HOST__ -u x --password-stdin
          docker push __HOST__/__BOT__/diagnose-test:latest
          T1=$(date +%s.%N)
          echo "PUSH took $(echo "($T1 - $T0)" | bc)s (token acquisition: ${{ steps.idtoken_write.outputs.token_ms }}ms)"
      - name: Pull it back (timed)
        run: |
          docker rmi __HOST__/__BOT__/diagnose-test:latest || true
          T0=$(date +%s.%N)
          __READ_LOGIN_STEP__
          docker pull __HOST__/__BOT__/diagnose-test:latest
          T1=$(date +%s.%N)
          echo "PULL took $(echo "($T1 - $T0)" | bc)s__PULL_TIMING_SUFFIX__"
      - name: Set up Helm
        uses: azure/setup-helm@v4
      - name: Push and pull a trivial Helm chart (timed)
        run: |
          helm create diagnose-chart >/dev/null
          helm package diagnose-chart >/dev/null
          T0=$(date +%s.%N)
          echo "${{ steps.idtoken_write.outputs.token }}" | helm registry login __HOST__ -u x --password-stdin
          helm push diagnose-chart-*.tgz oci://__HOST__/__BOT__
          T1=$(date +%s.%N)
          echo "HELM PUSH took $(echo "($T1 - $T0)" | bc)s"
          rm -rf diagnose-chart diagnose-chart-*.tgz
          T0=$(date +%s.%N)
          # "helm create" always scaffolds version 0.1.0 by default - no need to parse it back
          # out of a file already deleted above.
          helm pull oci://__HOST__/__BOT__/diagnose-chart --version 0.1.0
          T1=$(date +%s.%N)
          echo "HELM PULL took $(echo "($T1 - $T0)" | bc)s"
      - name: Summary
        run: |
          echo "### Diagnostics for __CLIENT_ID__" >> "$GITHUB_STEP_SUMMARY"
          echo "Docker push/pull and Helm push/pull both succeeded against __HOST__ - see step logs above for exact timings." >> "$GITHUB_STEP_SUMMARY"
"""
        # Sub-templates (read_id_token_step/read_login_step) are substituted in FIRST - they
        # carry their own __HOST__/__READ_AUDIENCE__ placeholders, which must still be live
        # when those generic passes run below. Doing this in the other order (confirmed live
        # with a real test render) leaves __HOST__/__READ_AUDIENCE__ literally unreplaced
        # wherever only the sub-template introduced them.
        workflow = (
            workflow_template
            .replace("__READ_ID_TOKEN_STEP__", read_id_token_step)
            .replace("__READ_LOGIN_STEP__", read_login_step)
            .replace("__CLIENT_ID__", client_id)
            .replace("__WRITE_AUDIENCE__", audience)
            .replace("__READ_AUDIENCE__", read_audience)
            .replace("__REPO_ORG__", repo_org)
            .replace("__REPO_NAME__", repo_name)
            .replace("__HOST__", forgejo_host)
            .replace("__BOT__", bot)
            .replace("__PULL_TIMING_SUFFIX__", pull_timing_suffix)
        )
        return f"""
<p class="muted">No credential exists anywhere for this identity to extract and reuse from
here - that is the entire point of <code>{html.escape(strategy)}</code> (Zero Trust, no stored
secret). {"GitHub" if is_github else "Forgejo"} mints a real token fresh, only inside a genuine
Actions run for this exact repo. The only honest test is running that real workflow - paste
this into <code>.github/workflows/diagnose.yml</code> in
<code>{html.escape(repo_org)}/{html.escape(repo_name)}</code>, dispatch it once
(<code>gh workflow run diagnose.yml</code>), then delete it. It builds a trivial image, pushes
it, pulls it back, and times each step - visible directly in the run's own logs and step
summary, not just reported back here.</p>
<p class="muted" style="background:#fff8e6; border:1px solid #ffe4a3; border-radius:8px; padding:.6rem .8rem;">
<b>Known gotcha, not a bug in this setup:</b> Forgejo caches each OIDC issuer's signing keys for
up to 10 minutes. If GitHub just rotated its key, this can transiently fail with
<code>RS256 key with kid "..." not found</code> - a one-off 401 that clears itself within that
window, confirmed live and documented in
<code>docs/1-ci-integrations/1.9-signed-jwt-auth.md</code>. Retry once before assuming
something here is actually broken.</p>
<div style="position:relative;">
<textarea id="diagWorkflow" readonly rows="16" style="width:100%; font-family:monospace; font-size:.75rem;" onclick="this.select();">{html.escape(workflow)}</textarea>
<button class="btn" type="button" style="position:absolute; top:.5rem; right:.5rem; padding:.35rem .8rem; font-size:.8rem;"
  onclick="
    var ta = document.getElementById('diagWorkflow');
    var btn = event.currentTarget;
    (navigator.clipboard ? navigator.clipboard.writeText(ta.value) : (ta.select(), document.execCommand('copy')));
    btn.textContent = 'Copied!';
    setTimeout(function () {{ btn.textContent = 'Copy'; }}, 1500);
  ">Copy</button>
</div>
<p class="muted" style="margin-top:.5rem;">No in-app "run" button is possible for
<code>{html.escape(strategy)}</code> - there's no credential in this cluster to run anything
with (see above). Copy the workflow above into
<code>{html.escape(repo_org)}/{html.escape(repo_name)}</code>'s
<code>.github/workflows/diagnose.yml</code>, run it once, then delete it.</p>"""

    def _handle_account_edit(self):
        identity = self._require_manager()
        if identity is None:
            return
        params = self._read_form()
        ns = params.get("ns", "").strip()
        name = params.get("name", "").strip()
        if not ns or not name:
            self._respond(400, "ns and name are both required")
            return
        updates = {
            "authStrategy": params.get("authStrategy", "").strip(),
            "scope": params.get("scope", "").strip(),
            "teamName": params.get("teamName", "").strip(),
            "accessLevel": params.get("accessLevel", "write").strip() or "write",
            "configureGithub": "configureGithub" in params,
            "configureForgejo": "configureForgejo" in params,
            "skipReadAccess": "skipReadAccess" in params,
        }
        before = (get_ciintegration(ns, name) or {}).get("spec", {})
        try:
            patch_ciintegration_spec(ns, name, updates)
            changed = [f"{k} → {v}" for k, v in updates.items() if before.get(k, False if isinstance(v, bool) else "") != v]
            append_audit(identity, "Patched spec", f"{name}: {', '.join(changed) or 'no changes'}")
            flash = f"saved {name!r} - takes effect on ci-integration-reconciler's next scheduled pass, not instantly."
        except Exception as e:  # noqa: BLE001 - this is an admin page, must still render
            flash = f"failed to save {name!r}: {e}"
        self._render_account(ns, name, "edit", flash=flash)

    def _handle_account_add_repo(self):
        identity = self._require_manager()
        if identity is None:
            return
        params = self._read_form()
        ns = params.get("ns", "").strip()
        name = params.get("name", "").strip()
        new_repo = params.get("repo", "").strip()
        if not ns or not name or not new_repo:
            self._respond(400, "ns, name, and repo are all required")
            return
        cr = get_ciintegration(ns, name)
        if cr is None:
            self._render_account(ns, name, "repo", flash=f"{name!r} not found - nothing done.")
            return
        spec = cr.get("spec", {})
        if spec.get("authStrategy") not in ("github-oidc", "forgejo-oidc"):
            self._render_account(ns, name, "repo", flash=(
                f"{name!r} uses {spec.get('authStrategy')!r}, which needs one dedicated "
                "Keycloak client per repo - switch its Auth strategy to github-oidc/"
                "forgejo-oidc first if you want multi-repo claim-matching. Nothing done."
            ))
            return
        # Folds the existing single repoName (if any) into repoNames rather than dropping it -
        # repoName/repoNames are mutually exclusive per the CRD, so this CR moves to the plural
        # form the first time a repo is added, keeping what it already covered.
        current = set(spec.get("repoNames") or [])
        if spec.get("repoName"):
            current.add(spec["repoName"])
        current.add(new_repo)
        try:
            patch_ciintegration_spec(ns, name, {"repoNames": sorted(current), "repoName": None})
            append_audit(identity, "Added repo", f"{name} → {new_repo}")
            flash = (
                f"added {new_repo!r} to {name!r} - now covers {', '.join(sorted(current))}. "
                "Takes effect on ci-integration-reconciler's next scheduled pass, not instantly."
            )
        except Exception as e:  # noqa: BLE001 - this is an admin page, must still render
            flash = f"failed to add {new_repo!r} to {name!r}: {e}"
        self._render_account(ns, name, "repo", flash=flash)

    def _handle_account_grant_access(self):
        """Grants an EXISTING identity (picked from a dropdown, never a new CR) access to a
        repo another identity already covers - same repoNames-folding rule as
        _handle_account_add_repo (the target must be github-oidc/forgejo-oidc), plus setting
        accessLevel on the target so reconcile_ci_integrations.py's per-repo team actually
        grants read vs write. The repo itself isn't "owned" by the identity whose detail page
        this form lives on - any identity already covering it could equally have been the one
        used to reach this form, the dropdown there just started from this repo's own repoOrg
        for convenience."""
        identity = self._require_manager()
        if identity is None:
            return
        params = self._read_form()
        target = params.get("target", "").strip()
        repo = params.get("repo", "").strip()
        access_level = params.get("accessLevel", "write").strip() or "write"
        # The account page this form was submitted from - results are shown back there.
        origin_ns, origin_name = params.get("ns", "").strip(), params.get("name", "").strip()
        def done(message):
            if origin_ns and origin_name:
                self._render_account(origin_ns, origin_name, "repo", flash=message)
            else:
                self._show("integrations", flash=message)
        if "|" not in target or not repo:
            self._respond(400, "target and repo are required")
            return
        target_ns, target_name = target.split("|", 1)
        cr = get_ciintegration(target_ns, target_name)
        if cr is None:
            done(f"{target_name!r} not found - nothing done.")
            return
        spec = cr.get("spec", {})
        if spec.get("authStrategy") not in ("github-oidc", "forgejo-oidc"):
            done((
                f"{target_name!r} uses {spec.get('authStrategy')!r}, which needs one "
                "dedicated Keycloak client per repo - switch its Auth strategy to "
                "github-oidc/forgejo-oidc first. Nothing done."
            ))
            return
        current = set(spec.get("repoNames") or [])
        if spec.get("repoName"):
            current.add(spec["repoName"])
        current.add(repo)
        try:
            patch_ciintegration_spec(target_ns, target_name, {
                "repoNames": sorted(current), "repoName": None, "accessLevel": access_level,
            })
            append_audit(identity, "Granted access", f"{target_name} → {repo} ({access_level})")
            flash = (
                f"granted {target_name!r} {access_level} access to {repo!r} - now covers "
                f"{', '.join(sorted(current))}. Takes effect on ci-integration-reconciler's "
                "next scheduled pass, not instantly."
            )
        except Exception as e:  # noqa: BLE001 - this is an admin page, must still render
            flash = f"failed to grant {target_name!r} access to {repo!r}: {e}"
        done(flash)

    def _handle_reprovision(self):
        identity = self._require_manager()
        if identity is None:
            return
        selected = self._read_form_multi("org_repo")
        if not selected:
            self._show("reprovision", flash="pick at least one repo from the dropdown - nothing done.")
            return
        results = []
        for org_repo in selected:
            org_repo = org_repo.strip()
            if "/" not in org_repo:
                results.append(f"{org_repo!r}: skipped, not a valid org/repo value")
                continue
            org, repo = org_repo.split("/", 1)
            if org not in ALLOWED_ORGS:
                # Same trust boundary as the webhook handler's own ALLOWED_ORGS check - a
                # manual admin action still shouldn't silently reach outside what this
                # receiver is configured to manage, even though it's behind SSO.
                results.append(f"{org}/{repo}: skipped, {org!r} is not in allowedOrgs {sorted(ALLOWED_ORGS)}")
                continue
            try:
                created, message = provision_repo(org, repo)
                if created:
                    append_audit(identity, "Re-provisioned", f"{org}/{repo}")
            except Exception as e:  # noqa: BLE001 - this is an admin page, must still render
                message = f"failed: {e}"
            results.append(f"{org}/{repo}: {message}")
        self._show("reprovision", flash=" | ".join(results))

    def log_message(self, fmt, *args):
        pass  # _respond already prints one line per request; skip BaseHTTPRequestHandler's own


def main():
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print(f"listening on :{PORT} (GitHub App configured: {github_app_configured()})", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
