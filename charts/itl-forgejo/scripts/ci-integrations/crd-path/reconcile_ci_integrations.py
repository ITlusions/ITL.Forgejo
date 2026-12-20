"""Reconciles every CIIntegration custom resource in CR_NAMESPACE on a schedule.

See templates/ci-integrations/crd-path/README.md for the full design rationale.
"""

import hashlib
import io
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request
from abc import ABC, abstractmethod
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import List, Optional, Tuple


def read_secret_file(path, default=None):
    # Secret *values* (passwords, tokens) are mounted files, not env vars - env vars are
    # visible via /proc/<pid>/environ to anyone with exec access, inherited by child
    # processes, and often leak into crash dumps/error-reporting tools that log the whole
    # environment. A mounted file avoids those incidental-leak vectors. This is not a
    # privilege-boundary fix - anyone with pods/exec into this container can read the file
    # just as easily (see execHardening in values.yaml for the actual exec-privilege work).
    try:
        with open(path) as f:
            return f.read().strip()
    except FileNotFoundError:
        if default is not None:
            return default
        raise


CR_NAMESPACE = os.environ["CR_NAMESPACE"]
FORGEJO_NAMESPACE = os.environ["FORGEJO_NAMESPACE"]
FORGEJO_RELEASE_NAME = os.environ["FORGEJO_RELEASE_NAME"]
KEYCLOAK_NAMESPACE = os.environ["KEYCLOAK_NAMESPACE"]
KEYCLOAK_CR_NAME = os.environ["KEYCLOAK_CR_NAME"]
KEYCLOAK_REALM = os.environ["KEYCLOAK_REALM"]
KEYCLOAK_URL = os.environ["KEYCLOAK_URL"].rstrip("/")
FORGEJO_ADMIN_USER = read_secret_file("/var/run/secrets/creds/username")
FORGEJO_ADMIN_PASS = read_secret_file("/var/run/secrets/creds/password")
ADMIN_SECRET_NAME = os.environ["ADMIN_SECRET_NAME"]
# Optional - only read if some CR actually has spec.configureGithub: true. Secret lives in
# FORGEJO_NAMESPACE (this Job's own namespace), key "token": a GitHub PAT (classic, "repo"
# scope) or fine-grained PAT with Secrets:write (client-secret/signed-jwt) and Variables:write
# (github-oidc audience variables) on the target repos. Never required just to reconcile CRs
# that don't opt into this.
GITHUB_TOKEN_SECRET_NAME = os.environ.get("GITHUB_TOKEN_SECRET_NAME", "")
# Alternative to the PAT: authenticate as a GitHub App. The Secret (FORGEJO_NAMESPACE) holds the App's
# numeric id under "app_id" and its private key under "pem"; every pass signs a short JWT, looks up
# the App's installation on the repo's org, and uses the resulting 1 hour installation token as
# GH_TOKEN. When set it takes precedence over GITHUB_TOKEN_SECRET_NAME. The App needs the permissions
# of whatever configureGithub writes (Actions variables for github-oidc).
GITHUB_APP_SECRET_NAME = os.environ.get("GITHUB_APP_SECRET_NAME", "")
GITHUB_API = "https://api.github.com"
# github-oidc + configureGithub with a repo list: the audiences live in the CR status and a changed repo
# scope rotates them automatically (see ensure_audience_in_status). AUTO_ROTATE_AUDIENCE=false restores
# the old behaviour (stop with an error and wait for the audience ConfigMap to be deleted by hand).
AUTO_ROTATE_AUDIENCE = os.environ.get("AUTO_ROTATE_AUDIENCE", "true").strip().lower() == "true"
# How long a rotated-out audience stays recorded in status.audiences.previous.
AUDIENCE_GRACE_HOURS = int(os.environ.get("AUDIENCE_GRACE_HOURS", "168") or "168")
# github-oidc + configureGithub: the Forgejo-generated audiences are written to these GitHub
# Actions variables, so a workflow can read `vars.FORGEJO_OIDC_AUDIENCE` instead of a pasted value.
AUDIENCE_VARIABLE = "FORGEJO_OIDC_AUDIENCE"
READ_AUDIENCE_VARIABLE = "FORGEJO_OIDC_READ_AUDIENCE"
# "exec" (default) calls `forgejo admin ...` directly via kubectl exec - this ServiceAccount's
# own pods/exec RBAC grant. "shim" instead POSTs to the exec-shim Service (see
# scripts/security/exec_shim.py / templates/security/shim-proxy.yaml) - this ServiceAccount then needs no
# K8s exec RBAC at all, see execHardening in values.yaml.
EXEC_STRATEGY = os.environ.get("EXEC_STRATEGY", "exec")
EXEC_SHIM_URL = os.environ.get("EXEC_SHIM_URL", "")
EXEC_SHIM_TOKEN = read_secret_file("/var/run/secrets/exec-shim/token", default="")
# external-oidc only: comma separated issuer URLs a CIIntegration may trust. Empty (the default)
# means the strategy is unusable, so a CR cannot point Forgejo's trust at an arbitrary issuer.
# Not a secret, hence a plain env var (set from ciIntegrationController.externalOidc.allowedIssuers).
EXTERNAL_OIDC_ALLOWED_ISSUERS = os.environ.get("EXTERNAL_OIDC_ALLOWED_ISSUERS", "")

FORGEJO_BASE = f"http://{FORGEJO_RELEASE_NAME}-http.{FORGEJO_NAMESPACE}.svc.cluster.local:3000"
MAPPER_NAME = "forgejo-audience"


def kubectl(*args, input=None):
    result = subprocess.run(["kubectl", *args], input=input, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"kubectl {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout


def forgejo_exec(*args):
    return kubectl("exec", "-n", FORGEJO_NAMESPACE, f"deploy/{FORGEJO_RELEASE_NAME}", "--", *args)


DNS_ATTEMPTS = 4


def _urlopen(request, timeout=None, attempts=None):
    """urllib's urlopen, but a failed DNS lookup is tried again (1, 2 and 4 seconds apart), and when it keeps failing the
    error names the request. A lookup that fails sends nothing, so a retry is safe for POST as well. Every other error
    (an HTTP status, a refused connection, a timeout) passes through untouched: those may have reached the server."""
    attempts = attempts or DNS_ATTEMPTS
    delay = 1
    for attempt in range(1, attempts + 1):
        try:
            return urllib.request.urlopen(request, timeout=timeout) if timeout else urllib.request.urlopen(request)
        except urllib.error.HTTPError:
            raise
        except urllib.error.URLError as error:
            if not isinstance(error.reason, socket.gaierror):
                raise
            if attempt == attempts:
                raise RuntimeError(f"{request.get_method()} {request.full_url}: the DNS lookup failed {attempts} times "
                                   f"({error.reason})") from None
            time.sleep(delay)
            delay *= 2


def exec_shim_call(path, body):
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {EXEC_SHIM_TOKEN}"}
    req = urllib.request.Request(
        f"{EXEC_SHIM_URL}{path}", data=json.dumps(body).encode(), headers=headers, method="POST"
    )
    try:
        with _urlopen(req) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"exec-shim {path} -> HTTP {e.code}: {e.read().decode(errors='replace')}") from None


def http(method, url, token=None, body=None, form=False, auth=None):
    data, headers = None, {}
    if body is not None:
        if form:
            data = "&".join(f"{k}={urllib.request.quote(str(v))}" for k, v in body.items()).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        else:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    if auth:
        import base64
        req.add_header("Authorization", "Basic " + base64.b64encode(f"{auth[0]}:{auth[1]}".encode()).decode())
    try:
        with _urlopen(req) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"{method} {url} -> HTTP {e.code}: {e.read().decode(errors='replace')}") from None


def read_secret_key(name, namespace, key):
    import base64
    encoded = kubectl("get", "secret", name, "-n", namespace, "-o", f"jsonpath={{.data.{key}}}")
    return base64.b64decode(encoded).decode()


def get_keycloak_admin_token():
    # Read cross-namespace at runtime rather than via a pod-level secretKeyRef, which only
    # works for a Secret in the pod's own namespace - this Job runs in FORGEJO_NAMESPACE, but
    # ADMIN_SECRET_NAME lives in KEYCLOAK_NAMESPACE. The RBAC for this is the same
    # ci-integration-reconciler-keycloak Role that already grants secrets:get there.
    client_id = read_secret_key(ADMIN_SECRET_NAME, KEYCLOAK_NAMESPACE, "client-id")
    client_secret = read_secret_key(ADMIN_SECRET_NAME, KEYCLOAK_NAMESPACE, "client-secret")
    _, body = http(
        "POST", f"{KEYCLOAK_URL}/realms/master/protocol/openid-connect/token",
        body={"grant_type": "client_credentials", "client_id": client_id, "client_secret": client_secret},
        form=True,
    )
    return body["access_token"]


def keycloak_admin(method, path, token, body=None):
    return http(method, f"{KEYCLOAK_URL}/admin/realms/{KEYCLOAK_REALM}{path}", token=token, body=body)


def _get_user(username):
    """The Forgejo user object, or None if it doesn't exist - a direct lookup instead of
    scanning one page of /admin/users, which silently missed every user past the first 50."""
    try:
        _, user = http("GET", f"{FORGEJO_BASE}/api/v1/users/{username}", auth=(FORGEJO_ADMIN_USER, FORGEJO_ADMIN_PASS))
        return user
    except RuntimeError as e:
        if "HTTP 404" in str(e):
            return None
        raise


def _set_user_login(username, allowed):
    # login_name/source_id are required by Forgejo's EditUserOption even when unchanged;
    # 0 is the local (non-LDAP/OAuth) source every bot account is created under.
    http("PATCH", f"{FORGEJO_BASE}/api/v1/admin/users/{username}", auth=(FORGEJO_ADMIN_USER, FORGEJO_ADMIN_PASS),
         body={"login_name": username, "source_id": 0, "prohibit_login": not allowed, "active": allowed})


def ensure_bot_account(username):
    # REST (Admin API), not kubectl exec + CLI - this account's own password is never used (it
    # only ever authenticates via the Authorized Integration, see ensure_authorized_integration
    # below), so a plain POST with a throwaway random password is equivalent to
    # --random-password, but shows up in Forgejo's own audit/activity log tied to the real
    # FORGEJO_ADMIN_USER identity instead of an untraced shell command. Still requires
    # FORGEJO_ADMIN_USER to be a site admin either way - Forgejo's permission model doesn't
    # offer a narrower "can create users" role, so this doesn't reduce what that account can
    # do, only moves this one call off exec.
    existing = _get_user(username)
    if existing is not None:
        # A bot disabled by revoke_integration() (integration deleted, then re-provisioned
        # under the same name) must come back to life, or the new integration can never log in.
        if existing.get("prohibit_login") or not existing.get("active", True):
            _set_user_login(username, allowed=True)
            return f"bot account {username} already exists - re-enabled"
        return f"bot account {username} already exists"
    http(
        "POST", f"{FORGEJO_BASE}/api/v1/admin/users",
        auth=(FORGEJO_ADMIN_USER, FORGEJO_ADMIN_PASS),
        body={
            "username": username, "email": f"{username}@itlusions.com",
            "password": secrets.token_urlsafe(24), "must_change_password": False,
        },
    )
    return f"created bot account {username}"


def ensure_keycloak_client(client_id, repo_provider, repo_org, repo_name, auth_strategy="client-secret"):
    if auth_strategy == "signed-jwt":
        # No secret at all - clientAuthenticatorType is set here, but (confirmed live, same
        # class of gap as the DEVICE login-flow bug) the CRD's own auth.certificate field does
        # NOT actually install the certificate. ensure_signed_jwt_cert() below does that part
        # via the Admin REST API directly, mirroring set_signed_jwt_cert.py in the
        # values.yaml-driven path.
        client_yaml = f"""
apiVersion: k8s.keycloak.org/v2alpha1
kind: KeycloakOIDCClient
metadata:
  name: {client_id}
  namespace: {KEYCLOAK_NAMESPACE}
  labels:
    app.kubernetes.io/name: forgejo
spec:
  keycloakCRName: {KEYCLOAK_CR_NAME}
  realm: {KEYCLOAK_REALM}
  client:
    displayName: "{client_id} CI package publish"
    description: "signed-JWT (RFC 7523) service account for {repo_provider}:{repo_org}/{repo_name} - CI signs its own token request, no stored secret"
    enabled: true
    loginFlows: ["SERVICE_ACCOUNT"]
    auth:
      method: client-jwt
"""
        kubectl("apply", "-f", "-", input=client_yaml)
        return f"Keycloak client {client_id} ensured (signed-jwt)"

    secret_name = f"{client_id}-client-secret"
    existing = kubectl("get", "secret", secret_name, "-n", KEYCLOAK_NAMESPACE,
                        "-o", "jsonpath={.data.client-secret}", input=None).strip() if _exists(
        "secret", secret_name, KEYCLOAK_NAMESPACE) else None

    if not existing:
        client_secret_value = secrets.token_urlsafe(24)
        secret_yaml = f"""
apiVersion: v1
kind: Secret
metadata:
  name: {secret_name}
  namespace: {KEYCLOAK_NAMESPACE}
  labels:
    app.kubernetes.io/name: forgejo
    app.kubernetes.io/managed-by: ci-integration-reconciler
    # A label, not an annotation - the Operator looks for this exact label to adopt a
    # pre-existing secret instead of reporting it missing (confirmed by the CR's own
    # "Secret ... not found with operator.keycloak.org/kind=KeycloakOIDCClient label" error
    # when this was first written as an annotation).
    operator.keycloak.org/kind: KeycloakOIDCClient
type: Opaque
stringData:
  client-secret: "{client_secret_value}"
"""
        kubectl("apply", "-f", "-", input=secret_yaml)

    client_yaml = f"""
apiVersion: k8s.keycloak.org/v2alpha1
kind: KeycloakOIDCClient
metadata:
  name: {client_id}
  namespace: {KEYCLOAK_NAMESPACE}
  labels:
    app.kubernetes.io/name: forgejo
spec:
  keycloakCRName: {KEYCLOAK_CR_NAME}
  realm: {KEYCLOAK_REALM}
  client:
    displayName: "{client_id} CI package publish"
    description: "client_credentials service account for {repo_provider}:{repo_org}/{repo_name} - gets a short-lived token for Forgejo's Authorized Integration"
    enabled: true
    loginFlows: ["SERVICE_ACCOUNT"]
    auth:
      method: client-secret
      secretRef:
        name: {secret_name}
        key: client-secret
"""
    kubectl("apply", "-f", "-", input=client_yaml)
    return f"Keycloak client {client_id} ensured"


def ensure_signed_jwt_cert(client_id, cert_secret_name, cert_secret_key="tls.crt"):
    # Mirrors set_signed_jwt_cert.py's multipart upload - inlined here rather than imported
    # since the CRD-driven reconciler and the values.yaml-driven Job run in separate
    # containers/ConfigMaps with no shared Python path between them.
    # A literal dot in the key name (the default, "tls.crt") must be backslash-escaped, or
    # kubectl's jsonpath treats it as a nested path instead of one key and silently returns an
    # empty string rather than an error - confirmed live (kubectl v1.36.1) that bracket-quoting
    # ({.data['tls.crt']}), which works with many other JSONPath implementations, does NOT work
    # here either; only {.data.tls\.crt} does. This was the actual cause of a 500 from
    # Keycloak's upload-certificate endpoint earlier - an empty cert_pem was being POSTed.
    escaped_key = cert_secret_key.replace(".", "\\.")
    cert_pem = kubectl("get", "secret", cert_secret_name, "-n", KEYCLOAK_NAMESPACE,
                        "-o", f"jsonpath={{.data.{escaped_key}}}", input=None).strip()
    import base64
    cert_pem = base64.b64decode(cert_pem).decode()

    token = get_keycloak_admin_token()
    _, clients = keycloak_admin("GET", f"/clients?clientId={client_id}", token)
    client_uuid = clients[0]["id"]

    _, existing = keycloak_admin("GET", f"/clients/{client_uuid}/certificates/jwt.credential", token)
    # Same normalization as set_signed_jwt_cert.py's identical check - Keycloak's stored
    # `certificate` has no line breaks, a PEM file's base64 body does. Confirmed live this
    # caused a spurious re-upload attempt (rejected by Keycloak with a 500) even when the
    # certificate was actually already correct.
    normalized_new = "".join(
        line for line in cert_pem.splitlines() if "BEGIN CERTIFICATE" not in line and "END CERTIFICATE" not in line
    )
    if existing and existing.get("certificate") == normalized_new:
        return f"signed-JWT cert on {client_id} already matches"

    boundary = "----itlforgejo-signed-jwt-boundary"
    body = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"keystoreFormat\"\r\n\r\nCertificate PEM\r\n"
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"cert.pem\"\r\n\r\n{cert_pem}\r\n"
        f"--{boundary}--\r\n"
    ).encode()
    req = urllib.request.Request(
        f"{KEYCLOAK_URL}/admin/realms/{KEYCLOAK_REALM}/clients/{client_uuid}/certificates/jwt.credential/upload-certificate",
        data=body,
        headers={"Authorization": f"Bearer {token}", "Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    with _urlopen(req):
        pass
    return f"Installed signed-JWT certificate on {client_id}"


def _find_or_create_team(org, team, body):
    team_id = None
    _, teams = http("GET", f"{FORGEJO_BASE}/api/v1/orgs/{org}/teams?limit=50", auth=(FORGEJO_ADMIN_USER, FORGEJO_ADMIN_PASS))
    for team_obj in teams or []:
        if team_obj["name"] == team:
            team_id = team_obj["id"]
            break
    if team_id is None:
        _, created = http(
            "POST", f"{FORGEJO_BASE}/api/v1/orgs/{org}/teams",
            auth=(FORGEJO_ADMIN_USER, FORGEJO_ADMIN_PASS),
            body=body,
        )
        team_id = created["id"]
    return team_id


def ensure_team_membership(org, team, username):
    """Org-wide (every repo under org) - used only for an org-wide integration (repoName/
    repoNames both unset). Any integration scoped to specific repos gets real per-repo access
    via ensure_repo_team_membership below instead, not this."""
    team_id = _find_or_create_team(org, team, {
        "name": team, "permission": "read", "includes_all_repositories": True,
        "units_map": {"repo.packages": "write"},
    })
    http("PUT", f"{FORGEJO_BASE}/api/v1/teams/{team_id}/members/{username}",
         auth=(FORGEJO_ADMIN_USER, FORGEJO_ADMIN_PASS))
    return f"{username} is a member of {org}/{team} (id {team_id}, org-wide)"


def _slugify(name):
    # Mirrors the webhook receiver's own slugify() (deterministic team-name derivation, not a
    # human-chosen name) - kept as a separate copy since these two scripts ship as independent
    # ConfigMap-mounted files, neither importing the other.
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def external_team_name(access_level, group_path, project):
    """Team name for external-oidc, unique per FULL project path (the plain name only has the
    project, so acme/api and other/api would share one team). Rule:
    ci-<level>-<slug(project) cut to fit>-<first 6 hex of sha256("<group_path>/<project>")>,
    at most 30 chars (Forgejo's team-name limit), charset [a-z0-9-]. Deterministic."""
    import hashlib
    digest = hashlib.sha256(f"{group_path}/{project}".encode()).hexdigest()[:6]
    prefix = f"ci-{access_level}-"
    room = 30 - len(prefix) - len(digest) - 1
    return f"{prefix}{_slugify(project)[:room].strip('-')}-{digest}"


def ensure_repo_team_membership(org, repo, access_level, username, team_name=None):
    """Real per-repo access, replacing the old org-wide ci-publishers team for any integration
    scoped to specific repos (spec.repoName/repoNames set): a dedicated team per (repo,
    access_level) pair, includes_all_repositories: False, with just that one repo explicitly
    attached - so an identity scoped to repo A genuinely cannot touch repo B's packages, unlike
    the old shared org-wide team every identity used to join regardless of its own repoName.
    Multiple identities can share this same team (and therefore the same access level on the
    same repo) without conflict - find-or-create, same as ensure_team_membership."""
    team = team_name or f"ci-{access_level}-{_slugify(repo)}"
    team_id = _find_or_create_team(org, team, {
        "name": team, "permission": access_level, "includes_all_repositories": False,
        "units_map": {"repo.packages": access_level},
    })
    # Idempotent - Forgejo's add-repo-to-team endpoint doesn't error on a repo already attached
    # (confirmed against Gitea/Forgejo's own PUT /teams/{id}/repos/{org}/{repo} semantics).
    # A 404 here means Forgejo has no repo by this name yet - real, not rare: a repo this
    # integration targets may exist on GitHub (repoProvider) without a same-named Forgejo repo
    # having been created yet to actually receive packages. Caught here rather than let bubble
    # up and fail the whole CR's phase - team membership itself still proceeds (so the bot is
    # ready the moment the Forgejo repo shows up), and the next scheduled reconcile retries the
    # attach on its own, no manual nudge needed.
    try:
        http("PUT", f"{FORGEJO_BASE}/api/v1/teams/{team_id}/repos/{org}/{repo}",
             auth=(FORGEJO_ADMIN_USER, FORGEJO_ADMIN_PASS))
        attach_note = ""
    except RuntimeError as e:
        if "HTTP 404" not in str(e):
            raise
        attach_note = (
            f" - WARNING: {org}/{repo} doesn't exist on Forgejo yet, so the team has no repo "
            "attached to it yet either; create that repo on Forgejo and this attaches itself "
            "on the next scheduled reconcile, no action needed here"
        )
    http("PUT", f"{FORGEJO_BASE}/api/v1/teams/{team_id}/members/{username}",
         auth=(FORGEJO_ADMIN_USER, FORGEJO_ADMIN_PASS))
    return (
        f"{username} is a member of {org}/{team} (id {team_id}, scoped to {org}/{repo} "
        f"only){attach_note}"
    )


def ensure_repo_access(spec, username):
    """Picks org-wide vs. per-repo team membership based on what spec.repo_name/repo_names
    actually carry - the single call site every CIAuthStrategy.provision() uses instead of
    calling ensure_team_membership directly, so this choice lives in exactly one place."""
    repos = spec.repo_names or ([spec.repo_name] if spec.repo_name else None)
    if not repos:
        return [ensure_team_membership(spec.org, spec.team, username)]
    extra = {"team_name": spec.access_team_name} if spec.access_team_name else {}
    return [ensure_repo_team_membership(spec.repo_org, r, spec.access_level, username, **extra) for r in repos]


def ensure_authorized_integration(client_id, username, scope):
    cm_name = f"ciintegration-{client_id}-audience"
    if _exists("configmap", cm_name, KEYCLOAK_NAMESPACE):
        audience = kubectl("get", "configmap", cm_name, "-n", KEYCLOAK_NAMESPACE,
                            "-o", "jsonpath={.data.audience}").strip()
        return audience, "Authorized Integration already created"

    name = f"{client_id} via Keycloak"
    issuer = f"{KEYCLOAK_URL}/realms/{KEYCLOAK_REALM}"
    claim_eq = f"azp={client_id}"

    if EXEC_STRATEGY == "shim":
        result = exec_shim_call("/create-authorized-integration", {
            "username": username, "name": name, "issuer": issuer,
            "claim_eq": claim_eq, "scope": scope,
        })
        audience = result["audience"]
    else:
        output = forgejo_exec(
            "forgejo", "admin", "user", "create-authorized-integration",
            "--username", username,
            "--name", name,
            "--issuer", issuer,
            "--claim-eq", claim_eq,
            "--scope", scope,
        )
        match = re.search(r'"audience":\s*"([^"]+)"', output)
        if not match:
            raise RuntimeError(f"could not parse 'audience' from create-authorized-integration output: {output!r}")
        audience = match.group(1)

    kubectl("create", "configmap", cm_name, "-n", KEYCLOAK_NAMESPACE, f"--from-literal=audience={audience}")
    return audience, f"created Authorized Integration, audience={audience}"


def _claim_rules_signature(claim_rules, issuer=None) -> str:
    """Canonical, order-independent string for the ConfigMap drift check below - same shape
    regardless of issuer (github-oidc/forgejo-oidc share this exact process and requirements,
    not just similar ones), so one signature format covers both. issuer is only passed for
    external-oidc, whose issuer is per CR (the other strategies have a fixed one) - leaving it
    out keeps every existing stored signature valid."""
    rules = sorted(_sorted_claim_in(flag, value) for flag, value in claim_rules)
    if issuer is not None:
        rules = [("--issuer", issuer), *rules]
    return json.dumps(rules, sort_keys=True)


def _sorted_claim_in(flag, value):
    """A --claim-in list is a set: the same repositories in another order are the same rule. The portal sorts
    spec.repoNames while Helm keeps the order of values.yaml, so without this a reorder alone would mint a new
    audience."""
    if flag == "--claim-in" and "=" in value:
        key, members = value.split("=", 1)
        return flag, key + "=" + ",".join(sorted(members.split(",")))
    return flag, value


def _canonical_recorded_rules(signature):
    """The same normalisation for a signature recorded before it existed. Rule order is kept as stored."""
    try:
        rules = json.loads(signature)
        return json.dumps([list(_sorted_claim_in(flag, value)) for flag, value in rules], sort_keys=True)
    except (TypeError, ValueError):
        return signature


def ensure_oidc_authorized_integration(client_id, username, scope, issuer, claim_rules, bind_issuer=False):
    # github-oidc/forgejo-oidc: no Keycloak client at all - Forgejo validates the external
    # issuer's own JWT directly (live.well-known/openid-configuration + jwks_uri discovery per
    # issuer, confirmed live against this instance's docs/source this session - see
    # docs/1-ci-integrations/1.9-signed-jwt-auth.md's "External-OIDC" section). claim_rules is
    # a list of (flag, "claim=value") tuples, e.g. [("--claim-eq", "repository=org/repo")] for
    # github-oidc or [("--claim-glob", "sub=repo:org/repo:*")] for forgejo-oidc - the caller
    # picks the right claim shape for the issuer, this function is issuer-agnostic.
    cm_name = f"ciintegration-{client_id}-oidc-audience"
    signature = _claim_rules_signature(claim_rules, issuer if bind_issuer else None)
    if _exists("configmap", cm_name, KEYCLOAK_NAMESPACE):
        data = kubectl("get", "configmap", cm_name, "-n", KEYCLOAK_NAMESPACE, "-o", "json")
        stored = json.loads(data).get("data", {})
        audience = stored.get("audience", "").strip()
        stored_signature = stored.get("claim_rules", "")
        # Forgejo has no update path for an Authorized Integration's claim rule (confirmed
        # live, multiple times - create-authorized-integration only creates) and mints a brand
        # new random audience every time it's called, so this can't just re-create silently:
        # that would orphan the old audience while every consumer still using it (not just the
        # one being added) keeps presenting a token scoped to an integration that no longer
        # matches. Surface the drift loudly instead of reporting Ready with a stale grant.
        if stored_signature and stored_signature != signature:
            raise RuntimeError(
                f"{client_id}: repo scope changed (spec now wants claim_rules={claim_rules!r}, "
                f"but the live Authorized Integration was created for a different set) and "
                f"Forgejo has no way to update an existing Authorized Integration's claim "
                f"rule. To apply this change: delete ConfigMap {cm_name!r} in namespace "
                f"{KEYCLOAK_NAMESPACE!r} to force a recreate - this mints a NEW audience, so "
                f"every repo/workflow currently using the OLD audience (not just the one being "
                f"added or removed) must have its forgejo-oidc-audience/FORGEJO_OIDC_AUDIENCE "
                f"input updated to match, or it will start failing. (github-oidc with configureGithub "
                f"and a repo list rotates by itself, see docs/1-ci-integrations/1.12-audience-distribution.md.) See "
                f"docs/1-ci-integrations/1.9-signed-jwt-auth.md."
            )
        return audience, "OIDC Authorized Integration already created"

    name = f"{client_id} via external OIDC"
    # No --repo: it restricts a repo-scoped *permission* (e.g. write:repository), and Forgejo's
    # own CLI rejects combining it with write:package (confirmed live - "invalid scope: cannot
    # be combined with scope write:package") since packages aren't a per-repo concept in Forgejo
    # at all. The claim rule below is what actually restricts which repo's CI can authenticate.
    args = ["forgejo", "admin", "user", "create-authorized-integration",
            "--username", username, "--name", name, "--issuer", issuer, "--scope", scope]
    for flag, value in claim_rules:
        args.extend([flag, value])

    if EXEC_STRATEGY == "shim":
        result = exec_shim_call("/create-authorized-integration", {
            "username": username, "name": name, "issuer": issuer, "scope": scope,
            "claim_rules": [{"flag": flag, "claim": value} for flag, value in claim_rules],
        })
        audience = result["audience"]
        kubectl("create", "configmap", cm_name, "-n", KEYCLOAK_NAMESPACE,
                f"--from-literal=audience={audience}", f"--from-literal=claim_rules={signature}")
        return audience, f"created OIDC Authorized Integration via shim (issuer={issuer}), audience={audience}"

    output = forgejo_exec(*args)
    match = re.search(r'"audience":\s*"([^"]+)"', output)
    if not match:
        raise RuntimeError(f"could not parse 'audience' from create-authorized-integration output: {output!r}")
    audience = match.group(1)

    kubectl("create", "configmap", cm_name, "-n", KEYCLOAK_NAMESPACE,
            f"--from-literal=audience={audience}", f"--from-literal=claim_rules={signature}")
    return audience, f"created OIDC Authorized Integration (issuer={issuer}), audience={audience}"


# --- audiences kept in the CR status, with automatic rotation on any change -------------------------
#
# For github-oidc with configureGithub and a repo list the CR itself is the source of truth:
#
#   status.audiences.write / .read   {value, inputs, since, source}
#   status.audiences.previous.<slot> {value, retireAfter}   (only while an old audience is still recorded)
#
# Forgejo cannot change an existing Authorized Integration, so a change to anything it was created from
# (the bot user, scope, issuer, claim rules = the repo list) means a NEW integration with a NEW audience.
# Because configureGithub writes the audience to the GitHub Actions variables in the same pass, a workflow
# that reads vars.FORGEJO_OIDC_AUDIENCE follows along.
# Safety order: (1) prove the GitHub variables can be written, (2) create the new integration,
# (3) record it in the status straight away (so a failure later in the pass cannot cause a second
# rotation), (4) only then the variables are written. The old integration is not deleted (Forgejo has no
# delete path here), so tokens for the old audience keep working until it is revoked in Forgejo.
# A CR that is deleted and created again starts without status, so it gets a new integration.

def _now_iso():
    return datetime.now(timezone.utc).isoformat()


def _create_authorized_integration(client_id, username, scope, issuer, claim_rules):
    """Always creates a new Authorized Integration and returns the audience Forgejo generated."""
    name = f"{client_id} via external OIDC"
    if EXEC_STRATEGY == "shim":
        result = exec_shim_call("/create-authorized-integration", {
            "username": username, "name": name, "issuer": issuer, "scope": scope,
            "claim_rules": [{"flag": flag, "claim": value} for flag, value in claim_rules],
        })
        return result["audience"]
    args = ["forgejo", "admin", "user", "create-authorized-integration",
            "--username", username, "--name", name, "--issuer", issuer, "--scope", scope]
    for flag, value in claim_rules:
        args.extend([flag, value])
    output = forgejo_exec(*args)
    match = re.search(r'"audience":\s*"([^"]+)"', output)
    if not match:
        raise RuntimeError(f"could not parse 'audience' from create-authorized-integration output: {output!r}")
    return match.group(1)


def _patch_audience_status(cr_name, audiences):
    kubectl("patch", "ciintegration", cr_name, "-n", CR_NAMESPACE, "--type=merge", "--subresource=status",
            "-p", json.dumps({"status": {"audiences": audiences}}))


def _integration_inputs(username, client_id, scope, issuer, claim_rules):
    """Everything that defines the Authorized Integration Forgejo is asked to create. All of it is
    recorded next to the audience, and any difference later means the audience no longer describes what
    the spec asks for: Forgejo cannot update an Authorized Integration, so a difference is a new one.
    Add a key here and it takes part in the comparison automatically."""
    return {"username": username, "integration": client_id, "scope": scope, "issuer": issuer,
            "claimRules": _claim_rules_signature(claim_rules)}


def _changed_inputs(state, inputs):
    """Names of the inputs that differ from what the recorded audience was created for. Empty means the
    audience is still right. A record without inputs cannot be verified, so it counts as changed."""
    recorded = state.get("inputs")
    if not recorded:
        return ["inputs (not recorded)"]
    changed = []
    for key in inputs:
        before = recorded.get(key)
        if key == "claimRules":
            before = _canonical_recorded_rules(before) if before else before
        if before != inputs[key]:
            changed.append(key)
    return sorted(changed)


def ensure_audience_in_status(spec, slot, client_id, scope, issuer, claim_rules, preflight):
    """One audience ("write" or "read") of a github-oidc integration, kept in spec.cr_name's status.
    Returns (audience, step). `preflight` runs right before a rotation and raises if the new audience
    could not be delivered afterwards, so nothing has changed yet when it fails."""
    inputs = _integration_inputs(spec.username, client_id, scope, issuer, claim_rules)
    state = (spec.status_audiences or {}).get(slot) or None

    def record(value, source):
        return {"value": value, "inputs": inputs, "since": _now_iso(), "source": source}

    if not state:
        audience = _create_authorized_integration(client_id, spec.username, scope, issuer, claim_rules)
        _patch_audience_status(spec.cr_name, {slot: record(audience, "created")})
        return audience, f"created the {slot} OIDC Authorized Integration, audience={audience}"

    changed = _changed_inputs(state, inputs)
    if not changed:
        return state["value"], "OIDC Authorized Integration already created"

    preflight()
    old = state["value"]
    audience = _create_authorized_integration(client_id, spec.username, scope, issuer, claim_rules)
    retire_after = (datetime.now(timezone.utc) + timedelta(hours=AUDIENCE_GRACE_HOURS)).isoformat()
    _patch_audience_status(spec.cr_name, {
        slot: record(audience, f"rotated: {', '.join(changed)} changed"),
        "previous": {slot: {"value": old, "retireAfter": retire_after}},
    })
    return audience, (f"{', '.join(changed)} changed: rotated the {slot} audience {old} -> {audience} "
                      f"(the old one stays recorded until {retire_after})")


def prune_retired_audiences(spec):
    """Drop previous audiences whose retireAfter has passed from the status."""
    previous = (spec.status_audiences or {}).get("previous") or {}
    now = datetime.now(timezone.utc)
    expired = {}
    for slot, entry in previous.items():
        try:
            if entry and datetime.fromisoformat(entry["retireAfter"]) <= now:
                expired[slot] = None  # a null removes the key in a merge patch
        except (KeyError, ValueError):
            expired[slot] = None
    if expired:
        _patch_audience_status(spec.cr_name, {"previous": expired})


def wait_for_keycloak_client(client_id, token, timeout=60, interval=3):
    # The KeycloakOIDCClient CR applied in ensure_keycloak_client() is reconciled
    # asynchronously by the Keycloak Operator - on a fresh client this can take a few seconds
    # longer than the rest of this reconcile pass, so poll instead of assuming it's already
    # there the moment the CR was applied.
    deadline = time.monotonic() + timeout
    while True:
        _, clients = keycloak_admin("GET", f"/clients?clientId={client_id}", token)
        if clients:
            return clients[0]
        if time.monotonic() >= deadline:
            raise RuntimeError(
                f"Keycloak client {client_id!r} still doesn't exist in realm {KEYCLOAK_REALM!r} "
                f"after {timeout}s - check the Keycloak Operator's reconciliation of the "
                f"KeycloakOIDCClient resource"
            )
        time.sleep(interval)


def ensure_source_creator_attribute(client, token, source_creator):
    # The KeycloakOIDCClient CRD has no attributes field, so the source-creator attribute is set
    # through the Admin REST API here, where this script holds the repoProvider/repoOrg/repoName
    # info to put in it.
    attributes = client.get("attributes") or {}
    if attributes.get("source-creator") == source_creator:
        return
    attributes["source-creator"] = source_creator
    client["attributes"] = attributes
    keycloak_admin("PUT", f"/clients/{client['id']}", token, body=client)


def ensure_audience_mapper(client_id, audience, source_creator):
    token = get_keycloak_admin_token()
    client = wait_for_keycloak_client(client_id, token)
    client_uuid = client["id"]
    ensure_source_creator_attribute(client, token, source_creator)

    _, mappers = keycloak_admin("GET", f"/clients/{client_uuid}/protocol-mappers/models", token)
    existing = next((m for m in mappers if m["name"] == MAPPER_NAME), None)

    payload = {
        "name": MAPPER_NAME,
        "protocol": "openid-connect",
        "protocolMapper": "oidc-audience-mapper",
        "config": {
            "included.client.audience": "",
            "included.custom.audience": audience,
            "access.token.claim": "true",
            "id.token.claim": "false",
            "introspection.token.claim": "true",
        },
    }
    if existing is None:
        keycloak_admin("POST", f"/clients/{client_uuid}/protocol-mappers/models", token, body=payload)
        return f"created audience mapper -> aud={audience}"
    if existing["config"].get("included.custom.audience") != audience:
        payload["id"] = existing["id"]
        keycloak_admin("PUT", f"/clients/{client_uuid}/protocol-mappers/models/{existing['id']}", token, body=payload)
        return f"updated audience mapper -> aud={audience}"
    return "audience mapper already correct"


# The gh CLI is only needed when a CR sets configureGithub, so it is downloaded on first use instead
# of by an init container on every run. Same pinned version and checksum as the former gh-bin init
# container (gh_2.63.0_checksums.txt).
GH_VERSION = "2.63.0"
GH_SHA256 = "a3a8df5164693e81acf9000b63a2da1a8aca25e4d2c640c466bcedf22c83d5fb"
GH_DIR = os.environ.get("GH_INSTALL_DIR", "/shared")


def ensure_gh():
    """Make sure `gh` is on PATH, downloading the pinned release once per run if it is not."""
    if shutil.which("gh"):
        return
    url = f"https://github.com/cli/cli/releases/download/v{GH_VERSION}/gh_{GH_VERSION}_linux_amd64.tar.gz"
    data, last_error = None, None
    for _ in range(8):  # the first DNS lookups of a fresh pod sometimes fail
        try:
            with urllib.request.urlopen(url, timeout=60) as response:
                data = response.read()
            break
        except Exception as error:  # noqa: BLE001 - retried, then reported below
            last_error = error
            time.sleep(3)
    if data is None:
        raise RuntimeError(f"could not download gh {GH_VERSION}: {last_error}")
    if hashlib.sha256(data).hexdigest() != GH_SHA256:
        raise RuntimeError(f"gh {GH_VERSION} download does not match the pinned checksum")
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        binary = archive.extractfile(f"gh_{GH_VERSION}_linux_amd64/bin/gh")
        target = os.path.join(GH_DIR, "gh")
        with open(target, "wb") as out:
            out.write(binary.read())
    os.chmod(target, 0o755)
    os.environ["PATH"] = GH_DIR + os.pathsep + os.environ.get("PATH", "")


def _b64url(data):
    import base64
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _github_app_jwt(app_id, private_key_pem):
    """A 9 minute RS256 JWT for the App, signed with the openssl CLI (already in the image for the
    keypair generation above), the private key only ever in a 0600 temp file that is removed again."""
    import tempfile
    now = int(time.time())
    signing_input = ".".join([
        _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}).encode()),
        _b64url(json.dumps({"iat": now - 60, "exp": now + 540, "iss": str(app_id)}).encode()),
    ])
    fd, key_path = tempfile.mkstemp(prefix="ghapp-", suffix=".pem")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(private_key_pem)
        result = subprocess.run(["openssl", "dgst", "-sha256", "-sign", key_path],
                                input=signing_input.encode(), capture_output=True)
    finally:
        os.remove(key_path)
    if result.returncode != 0:
        raise RuntimeError(f"signing the GitHub App JWT failed: {result.stderr.decode().strip()}")
    return f"{signing_input}.{_b64url(result.stdout)}"


def _github_api(method, path, bearer):
    request = urllib.request.Request(
        f"{GITHUB_API}{path}", method=method, data=b"" if method == "POST" else None,
        headers={"Authorization": f"Bearer {bearer}", "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28"})
    try:
        with _urlopen(request, timeout=30) as response:
            return json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as error:
        detail = error.read().decode(errors="replace")[:200]
        raise RuntimeError(f"GitHub {method} {path} -> HTTP {error.code}: {detail}") from error


_APP_TOKENS = {}


def github_app_token(org):
    """A GitHub App installation token for `org`, cached for the rest of this run."""
    if org in _APP_TOKENS:
        return _APP_TOKENS[org]
    app_id = read_secret_key(GITHUB_APP_SECRET_NAME, FORGEJO_NAMESPACE, "app_id").strip()
    pem = read_secret_key(GITHUB_APP_SECRET_NAME, FORGEJO_NAMESPACE, "pem")
    jwt = _github_app_jwt(app_id, pem)
    installation = _github_api("GET", f"/orgs/{org}/installation", jwt)
    token = _github_api("POST", f"/app/installations/{installation['id']}/access_tokens", jwt)["token"]
    _APP_TOKENS[org] = token
    return token


def github_token(org):
    """The token gh runs with: the GitHub App's installation token when GITHUB_APP_SECRET_NAME is set,
    otherwise the PAT in GITHUB_TOKEN_SECRET_NAME. Raises with the settings to fill in when neither is."""
    if GITHUB_APP_SECRET_NAME:
        if not org:
            raise RuntimeError("a GitHub org is needed to look up the GitHub App installation")
        return github_app_token(org)
    if not GITHUB_TOKEN_SECRET_NAME:
        raise RuntimeError(
            "spec.configureGithub is true but GITHUB_TOKEN_SECRET_NAME is not set - see "
            "ciIntegrationDefaults.githubTokenSecretName (or githubAppSecretName) in values.yaml"
        )
    return read_secret_key(GITHUB_TOKEN_SECRET_NAME, FORGEJO_NAMESPACE, "token")


def _gh_secrets_set(repo_org, repo_name, name_value_pairs):
    # Shared by every configureGithub path (client-secret's KEYCLOAK_CI_CLIENT_ID/SECRET and
    # signed-jwt's KEYCLOAK_CI_SIGNING_KEY below) - one tested gh CLI code path, not duplicated
    # per auth strategy. Uses the gh CLI itself (not a hand-rolled REST call) specifically so
    # GitHub's required client-side libsodium sealing of secret values is handled by gh, not
    # reimplemented here.
    gh_token = github_token(repo_org)
    ensure_gh()
    repo = f"{repo_org}/{repo_name}"
    env = {**os.environ, "GH_TOKEN": gh_token}

    for secret_name, value in name_value_pairs:
        result = subprocess.run(
            ["gh", "secret", "set", secret_name, "--repo", repo, "--body", value],
            capture_output=True, text=True, env=env,
        )
        if result.returncode != 0:
            raise RuntimeError(f"gh secret set {secret_name} --repo {repo} failed: {result.stderr.strip()}")
    return repo


def ensure_github_secrets(client_id, repo_org, repo_name):
    # Opt-in (spec.configureGithub: true) and off by default - this is the one step that
    # reaches outside the cluster and writes to a repo this chart doesn't own.
    client_secret = read_secret_key(f"{client_id}-client-secret", KEYCLOAK_NAMESPACE, "client-secret")
    repo = _gh_secrets_set(repo_org, repo_name, [
        ("KEYCLOAK_CI_CLIENT_ID", client_id),
        ("KEYCLOAK_CI_CLIENT_SECRET", client_secret),
    ])
    return f"set KEYCLOAK_CI_CLIENT_ID/SECRET on {repo} via gh"


def _forgejo_secrets_set(repo_org, repo_name, name_value_pairs):
    # Forgejo-provider equivalent of _gh_secrets_set - same "generate/read in-memory, write,
    # discard, never persist" discipline, just a different target instance (this one, not
    # GitHub) and REST instead of a CLI (Forgejo's Actions-secrets API has no official CLI the
    # way gh wraps GitHub's, so a direct call is the normal way to do this here, not a
    # workaround). Confirmed live (2026-11-30) via Forgejo's own swagger
    # (/repos/{owner}/{repo}/actions/secrets/{secretname}, PUT with {"data": value}) and a real
    # throwaway repo: write succeeds (201), and the secrets-list endpoint only ever returns
    # {name, created_at} - no value, confirming these are write-only exactly like GitHub's,
    # consistent with the earlier Forgejo-secrets-visibility research.
    repo = f"{repo_org}/{repo_name}"
    for secret_name, value in name_value_pairs:
        status, _ = http(
            "PUT", f"{FORGEJO_BASE}/api/v1/repos/{repo}/actions/secrets/{secret_name}",
            auth=(FORGEJO_ADMIN_USER, FORGEJO_ADMIN_PASS), body={"data": value},
        )
        if status not in (200, 201):
            raise RuntimeError(f"PUT .../actions/secrets/{secret_name} on {repo} -> unexpected HTTP {status}")
    return repo


def ensure_forgejo_secrets(client_id, repo_org, repo_name):
    # Forgejo-provider equivalent of ensure_github_secrets - same opt-in-via-configureForgejo
    # reasoning as configureGithub (see reconcile()): this chart does not assume every
    # repoProvider: forgejo integration wants its secrets auto-populated.
    client_secret = read_secret_key(f"{client_id}-client-secret", KEYCLOAK_NAMESPACE, "client-secret")
    repo = _forgejo_secrets_set(repo_org, repo_name, [
        ("KEYCLOAK_CI_CLIENT_ID", client_id),
        ("KEYCLOAK_CI_CLIENT_SECRET", client_secret),
    ])
    return f"set KEYCLOAK_CI_CLIENT_ID/SECRET on {repo} via Forgejo Actions-secrets API"


def ensure_forgejo_signing_key(repo_org, repo_name, private_key_pem):
    # Forgejo-provider equivalent of ensure_github_signing_key. The caller is responsible for
    # discarding private_key_pem from its own memory immediately after this returns, same as
    # the GitHub path.
    repo = _forgejo_secrets_set(repo_org, repo_name, [("KEYCLOAK_CI_SIGNING_KEY", private_key_pem)])
    return f"set KEYCLOAK_CI_SIGNING_KEY on {repo} via Forgejo Actions-secrets API"


def generate_signed_jwt_keypair(client_id):
    # Self-service path for authStrategy: signed-jwt + configureGithub: true with no
    # pre-existing signedJwt.certSecretName - generates exactly the keypair shape
    # docs/1-ci-integrations/1.9-signed-jwt-auth.md tells a human to run by hand
    # (openssl req -x509 -newkey rsa:2048 ...), confirmed present in this Job's own
    # python:3.12-slim image (/usr/bin/openssl, checked live). Uses a TemporaryDirectory so the
    # private key is removed from disk the moment this function returns, success or failure -
    # it is never written anywhere else, and the caller must discard its in-memory copy as soon
    # as the GitHub write succeeds (see ensure_github_signing_key below).
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        key_path = os.path.join(tmp, "key.pem")
        cert_path = os.path.join(tmp, "cert.pem")
        result = subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-keyout", key_path, "-out", cert_path,
             "-days", "365", "-nodes", "-subj", f"/CN={client_id}"],
            capture_output=True, text=True,
        )
        if result.returncode != 0:
            raise RuntimeError(f"openssl keypair generation for {client_id!r} failed: {result.stderr.strip()}")
        with open(cert_path) as f:
            cert_pem = f.read()
        with open(key_path) as f:
            key_pem = f.read()
    return cert_pem, key_pem


def ensure_signed_jwt_cert_secret(cert_secret_name, cert_pem):
    # Creates the cert-only Secret the bring-your-own-cert path otherwise expects a human to
    # have created themselves (see docs/1-ci-integrations/1.9-signed-jwt-auth.md's manual
    # `kubectl create secret tls` step) - same shape, same tls.crt key, just automated.
    secret_yaml = f"""
apiVersion: v1
kind: Secret
metadata:
  name: {cert_secret_name}
  namespace: {KEYCLOAK_NAMESPACE}
  labels:
    app.kubernetes.io/name: forgejo
    app.kubernetes.io/managed-by: ci-integration-reconciler
type: kubernetes.io/tls
stringData:
  tls.crt: |
{chr(10).join("    " + line for line in cert_pem.splitlines())}
  tls.key: "unused-placeholder"
"""
    kubectl("apply", "-f", "-", input=secret_yaml)
    return f"created {cert_secret_name} (certificate only)"


def ensure_github_signing_key(repo_org, repo_name, private_key_pem):
    # Reuses _gh_secrets_set - the exact same tested gh CLI invocation as
    # KEYCLOAK_CI_CLIENT_ID/SECRET above, not new/unverified logic. The caller is responsible
    # for discarding private_key_pem from its own memory immediately after this returns.
    repo = _gh_secrets_set(repo_org, repo_name, [("KEYCLOAK_CI_SIGNING_KEY", private_key_pem)])
    return f"set KEYCLOAK_CI_SIGNING_KEY on {repo} via gh"


def _gh_env(org=""):
    token = github_token(org)
    ensure_gh()
    return {**os.environ, "GH_TOKEN": token}


def _gh_variable_get(repo, name, env):
    """The variable's current value, or None when it does not exist. Any other failure (bad
    token, no access) raises, so a broken token is not mistaken for "not set yet"."""
    result = subprocess.run(["gh", "variable", "get", name, "--repo", repo],
                            capture_output=True, text=True, env=env)
    if result.returncode == 0:
        return result.stdout.strip()
    # gh says "variable NAME was not found" for a missing variable; the raw API says "HTTP 404 / Not Found".
    if "HTTP 404" in result.stderr or "not found" in result.stderr.lower():
        return None
    raise RuntimeError(f"gh variable get {name} --repo {repo} failed: {result.stderr.strip()}")


def _gh_variables_set(repo_org, repo_name, name_value_pairs, env):
    """Create or update each variable, touching GitHub only when the value differs, so the
    reconcile loop does not write on every pass but does repair a variable someone changed."""
    repo = f"{repo_org}/{repo_name}"
    changed = []
    for name, value in name_value_pairs:
        if _gh_variable_get(repo, name, env) == value:
            continue
        result = subprocess.run(["gh", "variable", "set", name, "--repo", repo, "--body", value],
                                capture_output=True, text=True, env=env)
        if result.returncode != 0:
            raise RuntimeError(f"gh variable set {name} --repo {repo} failed: {result.stderr.strip()}")
        changed.append(name)
    return changed


def ensure_github_audience_variables(spec, audience, read_audience, record=True):
    """Round trip for github-oidc: the audience Forgejo just generated goes back into the
    repo(s) it belongs to as Actions variables. Audiences are not secrets, hence variables."""
    if spec.repo_name:
        repo_names = [spec.repo_name]
    elif spec.repo_names:
        repo_names = list(spec.repo_names)
    else:
        return (f"org-wide integration: set {AUDIENCE_VARIABLE} as an organization variable "
                "yourself, there is no single repo to write it to")
    pairs = [(AUDIENCE_VARIABLE, audience)]
    if read_audience:
        pairs.append((READ_AUDIENCE_VARIABLE, read_audience))
    env = _gh_env(spec.repo_org)
    parts, delivered = [], []
    for repo_name in repo_names:
        changed = _gh_variables_set(spec.repo_org, repo_name, pairs, env)
        parts.append(f"{spec.repo_org}/{repo_name}: " + (", ".join(changed) if changed else "up to date"))
        delivered.append({"repo": f"{spec.repo_org}/{repo_name}", "state": "updated" if changed else "in sync",
                          "changed": changed})
    if record and spec.cr_name:
        _patch_delivery_status(spec.cr_name, delivered)
    return "GitHub variables " + "; ".join(parts)


def _patch_delivery_status(cr_name, repos):
    """What the last delivery did per repo, for the portal. A list, not a map: a merge patch replaces a list as a
    whole, so a repo that left the scope does not linger."""
    kubectl("patch", "ciintegration", cr_name, "-n", CR_NAMESPACE, "--type=merge", "--subresource=status",
            "-p", json.dumps({"status": {"delivery": {"checkedAt": _now_iso(), "repos": repos}}}))


def _exists(kind, name, namespace):
    result = subprocess.run(["kubectl", "get", kind, name, "-n", namespace],
                             capture_output=True, text=True)
    return result.returncode == 0


def patch_status(name, phase, message, audience=None, read_audience=None):
    status = {"phase": phase, "message": message,
              "lastReconcileTime": datetime.now(timezone.utc).isoformat()}
    if audience:
        status["audience"] = audience
    if read_audience:
        status["readAudience"] = read_audience
    patch = json.dumps({"status": status})
    kubectl("patch", "ciintegration", name, "-n", CR_NAMESPACE,
            "--type=merge", "--subresource=status", "-p", patch)


@dataclass
class IntegrationSpec:
    """Everything one CIIntegration CR's reconcile pass needs, built once in reconcile() from
    the CR's own .spec and handed to whichever CIAuthStrategy.provision() applies - so no
    strategy class needs its own ad-hoc argument list, and adding a spec field doesn't mean
    touching every strategy's signature."""

    client_id: str
    username: str
    org: str
    team: str
    access_level: str
    scope: str
    repo_provider: str
    repo_org: str
    # Exactly one of repo_name/repo_names is set, or neither - see repo_scope_label below for
    # what each combination means. client-secret/signed-jwt require repo_name specifically (a
    # single repo owns the Keycloak client); only the OIDC strategies accept all three shapes,
    # since claim-matching (not a dedicated client) is what scopes access there.
    repo_name: Optional[str]
    repo_names: Optional[List[str]]
    # OIDC strategies only (see _OidcStrategy.provision) - opts a CR out of the default,
    # automatically-provisioned companion read:package Authorized Integration.
    skip_read_access: bool
    configure_github: bool
    configure_forgejo: bool
    signed_jwt_cert_secret_name: Optional[str]
    signed_jwt_cert_secret_key: str
    # external-oidc only (spec.oidc); defaults keep every other strategy's construction unchanged.
    oidc_issuer: Optional[str] = None
    oidc_preset: str = "gitlab"
    oidc_require_protected_ref: bool = True
    oidc_ref_patterns: Optional[List[str]] = None
    oidc_delivery: str = "manual"
    # Set only by ExternalOidcStrategy._access_spec; None keeps the github/forgejo team names.
    access_team_name: Optional[str] = None
    # The CR's own name and its status.audiences as read at the start of the pass. Without cr_name the
    # audiences stay in the ConfigMap exactly as before (see _OidcStrategy.can_rotate_audiences).
    cr_name: Optional[str] = None
    status_audiences: Optional[dict] = None
    # static only (see StaticTokenStrategy): the Argo CD repository Secret and the repo URL it serves.
    static_secret_namespace: Optional[str] = None
    static_secret_name: Optional[str] = None
    static_repo_url: Optional[str] = None

    @property
    def repo_scope_label(self) -> str:
        """Human-readable repo scope for logging/source-creator - mirrors the three shapes
        _OidcStrategy's claim-rule builder below actually produces."""
        if self.repo_name:
            return self.repo_name
        if self.repo_names:
            return "{" + ",".join(self.repo_names) + "}"
        return "*"  # org-wide

    @property
    def source_creator(self) -> str:
        return f"{self.repo_provider}:{self.repo_org}/{self.repo_scope_label}"

    def require_single_repo(self, auth_strategy_name: str) -> str:
        """client-secret/signed-jwt need exactly one repo - there's one Keycloak client, not a
        claim rule, so "multiple repos" or "org-wide" has nothing to scope against."""
        if self.repo_names or not self.repo_name:
            raise RuntimeError(
                f"authStrategy {auth_strategy_name!r} requires a single spec.repoName - "
                f"spec.repoNames (multi-repo) and org-wide (neither set) only apply to "
                f"github-oidc/forgejo-oidc, where claim-matching (not a dedicated Keycloak "
                f"client) is what scopes access."
            )
        return self.repo_name

    def check_configure_provider(self, flag_name: str, expected_provider: str) -> None:
        if self.repo_provider != expected_provider:
            raise RuntimeError(
                f"spec.{flag_name} is true but spec.repoProvider is {self.repo_provider!r}, "
                f"not {expected_provider!r}"
            )


class CIAuthStrategy(ABC):
    """One `authStrategy` value's complete behavior - replaces what used to be `if/elif
    auth_strategy == ...` branches scattered through reconcile() with one polymorphic call per
    CR.
    """

    @property
    @abstractmethod
    def name(self) -> str:
        """The exact `spec.authStrategy` string this class handles."""

    @abstractmethod
    def provision(self, spec: IntegrationSpec) -> Tuple[List[str], Optional[str], Optional[str]]:
        """Does everything this strategy needs for one CIIntegration CR - bot account,
        Keycloak client (or none, for the OIDC strategies), Authorized Integration, and the
        configureGithub/configureForgejo secret-handoff if requested. Returns
        (steps, audience, read_audience): steps is the list of human-readable status strings
        reconcile() joins into the CR's .status.message; audience is the Forgejo-generated
        `aud` value for .status.audience, or None if this strategy never got far enough to have
        one; read_audience is the companion read:package Authorized Integration's `aud` for
        .status.readAudience (OIDC strategies only, unless spec.skip_read_access - see
        _OidcStrategy.provision - every other strategy always returns None here, since
        client-secret/signed-jwt have no equivalent auto-provisioned read companion).
        """

    @abstractmethod
    def cleanup(self, spec: IntegrationSpec) -> None:
        """Remove whatever provision() created, for a CIIntegration CR that's been deleted.
        Not actually callable today by any real caller - reconcile()/main() only ever create,
        never delete, so this is unused in practice right now, but kept abstract (not just
        absent) so "this strategy's cleanup story" is a visible, explicit gap in the class
        itself rather than something only discoverable by reading docs. Every concrete
        strategy below raises NotImplementedError with the same underlying reason: Forgejo's
        `create-authorized-integration` has no delete/list CLI or REST counterpart at all
        (confirmed live, multiple times this session) - there is nothing any of these classes
        *could* call to clean up an Authorized Integration even if this were wired up.
        """


def _no_authorized_integration_cleanup(strategy_name: str) -> None:
    raise NotImplementedError(
        f"{strategy_name}: Forgejo has no delete/list path for an Authorized Integration at "
        "all (confirmed live this session) - there is nothing to call here even if a caller "
        "existed. An orphaned integration from a deleted CIIntegration CR stays in Forgejo's "
        "database, dormant, until someone with direct DB access removes it."
    )


class ClientSecretStrategy(CIAuthStrategy):
    name = "client-secret"

    def provision(self, spec):
        repo_name = spec.require_single_repo(self.name)
        steps = [ensure_bot_account(spec.username)]
        steps.append(ensure_keycloak_client(spec.client_id, spec.repo_provider, spec.repo_org, repo_name, self.name))
        steps.extend(ensure_repo_access(spec, spec.username))
        audience, step = ensure_authorized_integration(spec.client_id, spec.username, spec.scope)
        steps.append(step)
        steps.append(ensure_audience_mapper(spec.client_id, audience, spec.source_creator))

        if spec.configure_github:
            spec.check_configure_provider("configureGithub", "github")
            steps.append(ensure_github_secrets(spec.client_id, spec.repo_org, repo_name))
        elif spec.configure_forgejo:
            spec.check_configure_provider("configureForgejo", "forgejo")
            steps.append(ensure_forgejo_secrets(spec.client_id, spec.repo_org, repo_name))

        return steps, audience, None

    def cleanup(self, spec):
        _no_authorized_integration_cleanup(self.name)


# authStrategy "static": a long-lived Forgejo access token for the bot account, written to a Secret
# as an Argo CD repository credential. Argo CD's OCI repositories take only a username and password,
# and the OIDC and client-credentials tokens expire within minutes, so a static token is the only
# form that works there. The token value is never printed or logged.
STATIC_TOKEN_SCOPE_BY_ACCESS = {"read": "read:package", "write": "write:package"}


def static_token_scope(access_level, scope):
    """accessLevel decides what the bot may do; the token scope must match it, so the two cannot
    drift apart (a read token with write scope, or the reverse, is rejected before any call)."""
    expected = STATIC_TOKEN_SCOPE_BY_ACCESS.get(access_level)
    if expected is None:
        raise RuntimeError(f"static credential: accessLevel must be read or write, got {access_level!r}")
    if scope != expected:
        raise RuntimeError(
            f"static credential: accessLevel {access_level} needs spec.scope {expected}, got {scope!r}"
        )
    return expected


def argocd_repo_url(repo_url):
    """Argo CD's OCI repository URL has no oci:// prefix; enableOCI selects the protocol."""
    return repo_url[len("oci://"):] if repo_url.startswith("oci://") else repo_url


def ensure_static_token_secret(spec):
    scope = static_token_scope(spec.access_level, spec.scope)
    namespace, name = spec.static_secret_namespace, spec.static_secret_name
    if _exists("secret", name, namespace):
        # Forgejo shows a token only once, so an existing Secret is kept as it is. Minting a new token
        # here would leave Argo CD on a token nobody can read back, and the old one still valid.
        return f"static credential {namespace}/{name} exists, token kept"
    token_name = f"argocd-static-{spec.cr_name}"
    # The Secret is missing, so any token with this name is one nobody holds (its value cannot be read
    # back from Forgejo). Revoke it first, so the new token can take the name.
    try:
        http("DELETE", f"{FORGEJO_BASE}/api/v1/users/{spec.username}/tokens/{token_name}?sudo={spec.username}",
             auth=(FORGEJO_ADMIN_USER, FORGEJO_ADMIN_PASS))
    except RuntimeError as e:
        if "HTTP 404" not in str(e):
            raise
    _, created = http(
        "POST", f"{FORGEJO_BASE}/api/v1/users/{spec.username}/tokens?sudo={spec.username}",
        auth=(FORGEJO_ADMIN_USER, FORGEJO_ADMIN_PASS),
        body={"name": token_name, "scopes": [scope]},
    )
    secret = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {
            "name": name,
            "namespace": namespace,
            "labels": {
                "argocd.argoproj.io/secret-type": "repository",
                "app.kubernetes.io/managed-by": "ci-integration-reconciler",
            },
        },
        "type": "Opaque",
        "stringData": {
            "type": "helm",
            "name": spec.cr_name,
            "url": argocd_repo_url(spec.static_repo_url),
            "enableOCI": "true",
            "username": spec.username,
            "password": created["sha1"],
        },
    }
    kubectl("apply", "-f", "-", input=json.dumps(secret))
    return f"static credential {namespace}/{name} created for {spec.username} ({scope})"


class StaticTokenStrategy(CIAuthStrategy):
    name = "static"

    def provision(self, spec):
        spec.require_single_repo(self.name)
        if not spec.static_secret_name or not spec.static_repo_url:
            raise RuntimeError(
                "authStrategy 'static' needs spec.staticCredential.secretName and spec.staticCredential.repoURL"
            )
        steps = [ensure_bot_account(spec.username)]
        steps.extend(ensure_repo_access(spec, spec.username))
        steps.append(ensure_static_token_secret(spec))
        return steps, None, None

    def cleanup(self, spec):
        _no_authorized_integration_cleanup(self.name)


class SignedJwtStrategy(CIAuthStrategy):
    name = "signed-jwt"

    def provision(self, spec):
        repo_name = spec.require_single_repo(self.name)
        steps = [ensure_bot_account(spec.username)]
        steps.append(ensure_keycloak_client(spec.client_id, spec.repo_provider, spec.repo_org, repo_name, self.name))

        # Only set (and only non-None) when THIS pass generated a fresh keypair - never
        # populated for the bring-your-own-cert path, since this cluster never sees that
        # private key at all in that case. Discarded (set back to None) the moment the
        # GitHub/Forgejo write below succeeds, so it doesn't outlive its one use.
        generated_private_key_pem = None
        cert_secret_name = spec.signed_jwt_cert_secret_name
        if not cert_secret_name:
            if not (spec.configure_github or spec.configure_forgejo):
                raise RuntimeError(
                    "authStrategy is 'signed-jwt' with no signedJwt.certSecretName and "
                    "neither configureGithub nor configureForgejo is true - either supply a "
                    "pre-existing cert Secret (bring-your-own-cert, see "
                    "docs/1-ci-integrations/1.9-signed-jwt-auth.md) or set configureGithub/"
                    "configureForgejo: true for the reconciler to generate and hand off a "
                    "keypair automatically."
                )
            cert_secret_name = f"{spec.client_id}-signed-jwt-cert"
            cert_pem, generated_private_key_pem = generate_signed_jwt_keypair(spec.client_id)
            steps.append(ensure_signed_jwt_cert_secret(cert_secret_name, cert_pem))
        steps.append(ensure_signed_jwt_cert(spec.client_id, cert_secret_name, spec.signed_jwt_cert_secret_key))

        steps.extend(ensure_repo_access(spec, spec.username))
        audience, step = ensure_authorized_integration(spec.client_id, spec.username, spec.scope)
        steps.append(step)
        steps.append(ensure_audience_mapper(spec.client_id, audience, spec.source_creator))

        if spec.configure_github or spec.configure_forgejo:
            flag_name = "configureGithub" if spec.configure_github else "configureForgejo"
            expected_provider = "github" if spec.configure_github else "forgejo"
            spec.check_configure_provider(flag_name, expected_provider)
            if generated_private_key_pem is None:
                raise RuntimeError(
                    f"{flag_name} is true with authStrategy 'signed-jwt' but "
                    "signedJwt.certSecretName was already given (bring-your-own-cert) - this "
                    "cluster never sees that private key, so there is nothing to hand off "
                    "automatically. Either drop signedJwt.certSecretName for the "
                    "fully-automated path, or write the matching secret yourself."
                )
            if spec.configure_github:
                steps.append(ensure_github_signing_key(spec.repo_org, repo_name, generated_private_key_pem))
            else:
                steps.append(ensure_forgejo_signing_key(spec.repo_org, repo_name, generated_private_key_pem))
            generated_private_key_pem = None  # discarded immediately after its one use

        return steps, audience, None

    def cleanup(self, spec):
        _no_authorized_integration_cleanup(self.name)


class _OidcStrategy(CIAuthStrategy):
    """Shared shape of github-oidc/forgejo-oidc: no Keycloak client, no secret, no keypair -
    the CI side's own ambient token is presented straight to Forgejo. See
    docs/1-ci-integrations/1.9-signed-jwt-auth.md's "External-OIDC" section for what's
    live-verified vs. not for each.

    Repo scope is three-way, picked by which of spec.repo_name/repo_names is set - single-repo
    (--claim-eq), an explicit multi-repo list (--claim-in/--claim-glob-in), or org-wide (neither
    set). Forgejo's CLI already supports all three claim shapes natively (confirmed via
    `forgejo admin user create-authorized-integration --help`); this only ever picks which one
    to use, never invents new matching behavior. Broader scope is a real, deliberate blast-
    radius tradeoff - see docs/1-ci-integrations/1.2-security.md's note on packages.write
    getting its own client instead of sharing packages.read's for the same reasoning applied
    one level up (one compromised repo in a multi-repo/org-wide grant can act as every other
    repo in that same grant; a single-repo grant can't)."""

    expected_repo_provider: str

    def _single_claim(self, spec: IntegrationSpec, repo_name: str):
        raise NotImplementedError

    def _multi_claim(self, spec: IntegrationSpec, repo_names: List[str]):
        raise NotImplementedError

    def _org_claim(self, spec: IntegrationSpec):
        raise NotImplementedError

    def _issuer_and_claims(self, spec: IntegrationSpec):
        if spec.repo_name:
            claims = self._single_claim(spec, spec.repo_name)
        elif spec.repo_names:
            claims = self._multi_claim(spec, spec.repo_names)
        else:
            claims = self._org_claim(spec)
        return self.issuer, claims

    @property
    def issuer(self) -> str:
        raise NotImplementedError

    # Only github-oidc can hand the audience back: it writes GitHub Actions variables.
    writes_audience_variables = False
    # True when the issuer is per CR rather than fixed per strategy (external-oidc), so a changed
    # issuer must trip the same "audience would change" protection as a changed claim rule.
    bind_issuer = False

    def _access_spec(self, spec: IntegrationSpec) -> IntegrationSpec:
        """The spec ensure_repo_access sees. github-oidc/forgejo-oidc use repoOrg as the Forgejo
        org (their repos are mirrored under the same name); external-oidc overrides this."""
        return spec

    def provision(self, spec):
        if spec.configure_forgejo or (spec.configure_github and not self.writes_audience_variables):
            raise RuntimeError(
                f"configureGithub/configureForgejo has no effect with authStrategy "
                f"{self.name!r} - there is no secret or keypair to write anywhere for an OIDC "
                f"strategy (only github-oidc with configureGithub writes the audience variables), "
                f"remove the flag."
            )
        if spec.repo_provider != self.expected_repo_provider:
            raise RuntimeError(f"authStrategy {self.name!r} requires repoProvider: {self.expected_repo_provider}")

        steps = [ensure_bot_account(spec.username)]
        steps.extend(ensure_repo_access(self._access_spec(spec), spec.username))
        issuer, claim_rules = self._issuer_and_claims(spec)
        # Only passed when needed, so the call shape for github-oidc/forgejo-oidc is unchanged.
        extra = {"bind_issuer": True} if self.bind_issuer else {}
        in_status = self.can_rotate_audiences(spec)
        if in_status:
            audience, step = ensure_audience_in_status(
                spec, "write", spec.client_id, spec.scope, issuer, claim_rules,
                lambda: self._rotation_preflight(spec))
        else:
            audience, step = ensure_oidc_authorized_integration(
                spec.client_id, spec.username, spec.scope, issuer, claim_rules, **extra
            )
        steps.append(step)

        read_audience = None
        if not spec.skip_read_access and in_status:
            read_audience, read_step = ensure_audience_in_status(
                spec, "read", f"{spec.client_id}-read", "read:package", issuer, claim_rules,
                lambda: self._rotation_preflight(spec))
            steps.append(read_step)
        elif not spec.skip_read_access:
            # Default-on companion: a repo that publishes almost always also needs to read
            # packages in its own CI (install a sibling dependency, verify its own publish) -
            # same bot account, same repo scope, read:package instead of spec.scope. A
            # DIFFERENT client_id for the audience ConfigMap/Authorized Integration name (not
            # spec.client_id) - it's a second, independent Authorized Integration record, not
            # the write one reused. spec.skip_read_access: true opts a CR out entirely (e.g. a
            # repo that genuinely never installs anything from Forgejo).
            read_audience, read_step = ensure_oidc_authorized_integration(
                f"{spec.client_id}-read", spec.username, "read:package", issuer, claim_rules, **extra
            )
            steps.append(read_step)

        if spec.configure_github:
            spec.check_configure_provider("configureGithub", "github")
            steps.append(ensure_github_audience_variables(spec, audience, read_audience))

        if in_status:
            prune_retired_audiences(spec)

        return steps, audience, read_audience

    def can_rotate_audiences(self, spec) -> bool:
        """The audiences live in the CR status and rotate on a scope change only when the new value
        reaches the workflows by itself: github-oidc with configureGithub and a repo list (an org-wide
        integration has no repo to write a variable to). Everything else keeps the ConfigMap flow."""
        return bool(AUTO_ROTATE_AUDIENCE and self.writes_audience_variables and spec.cr_name
                    and spec.configure_github and (spec.repo_name or spec.repo_names) and not self.bind_issuer)

    def _rotation_preflight(self, spec):
        """Before a rotation: prove the GitHub variables can be written, by writing the audiences that
        are current. Raises (leaving everything unchanged) when they cannot, e.g. HTTP 403."""
        recorded = spec.status_audiences or {}
        write = (recorded.get("write") or {}).get("value")
        if write:
            ensure_github_audience_variables(spec, write, (recorded.get("read") or {}).get("value"), record=False)

    def cleanup(self, spec):
        _no_authorized_integration_cleanup(self.name)


class GithubOidcStrategy(_OidcStrategy):
    name = "github-oidc"
    expected_repo_provider = "github"
    writes_audience_variables = True
    issuer = "https://token.actions.githubusercontent.com"

    def _single_claim(self, spec, repo_name):
        return [("--claim-eq", f"repository={spec.repo_org}/{repo_name}")]

    def _multi_claim(self, spec, repo_names):
        repos = ",".join(f"{spec.repo_org}/{r}" for r in repo_names)
        return [("--claim-in", f"repository={repos}")]

    def _org_claim(self, spec):
        return [("--claim-eq", f"repository_owner={spec.repo_org}")]


class ForgejoOidcStrategy(_OidcStrategy):
    name = "forgejo-oidc"
    expected_repo_provider = "forgejo"
    issuer = "urn:forgejo:authorized-integrations:actions"

    def _single_claim(self, spec, repo_name):
        return [("--claim-glob", f"sub=repo:{spec.repo_org}/{repo_name}:*")]

    def _multi_claim(self, spec, repo_names):
        globs = ",".join(f"repo:{spec.repo_org}/{r}:*" for r in repo_names)
        return [("--claim-glob-in", f"sub={globs}")]

    def _org_claim(self, spec):
        return [("--claim-glob", f"sub=repo:{spec.repo_org}/*:*")]


# external-oidc platform presets. ONE table per platform so a wrong claim name is a one-line fix.
# GitLab values are taken from GitLab's ID token documentation and are UNVERIFIED against the
# GitLab version actually in use (see docs/1-ci-integrations/1.10-external-oidc.md).
@dataclass(frozen=True)
class OidcPreset:
    project_claim: str  # exact match against "<repoOrg>/<repoName>"
    protected_ref_claim: str  # string claim that must equal protected_ref_value
    protected_ref_value: str
    ref_claim: str  # branch or tag name, glob-matched against spec.oidc.refPatterns


OIDC_PRESETS = {
    "gitlab": OidcPreset(
        project_claim="project_path",
        protected_ref_claim="ref_protected",
        protected_ref_value="true",
        ref_claim="ref",
    ),
}

def _deliver_manually(spec: "IntegrationSpec", audience: str, read_audience: Optional[str]) -> str:
    # Deliberately does nothing outside Forgejo: the audience stays in the audience ConfigMap and
    # status only, and no external platform API is called. Ready must not be read as "consumer
    # configured", so the message says what is still open.
    return (
        "identity is Ready but the audience still has to be handed to the external party "
        "(handover sheet); nothing was configured on the external platform"
    )


# One entry per spec.oidc.delivery value. A future automated mode (e.g. setting a CI variable
# through the platform's API) adds an implementation here and an enum value in the CRD; it needs
# platform credentials held by the reconciler, which the manual mode deliberately does not have.
AUDIENCE_DELIVERY = {"manual": _deliver_manually}


def deliver_audience(spec: "IntegrationSpec", audience: str, read_audience: Optional[str]) -> str:
    """The single place an external-oidc audience leaves the reconciler's own state. Same call
    shape as ensure_github_audience_variables (spec, audience, read_audience) -> status message,
    raising RuntimeError on failure so reconcile() reports phase Failed."""
    try:
        implementation = AUDIENCE_DELIVERY[spec.oidc_delivery]
    except KeyError:
        raise RuntimeError(
            f"unknown spec.oidc.delivery {spec.oidc_delivery!r}. Choices: {', '.join(AUDIENCE_DELIVERY)}"
        ) from None
    return implementation(spec, audience, read_audience)


_ISSUER_RE = re.compile(r"https://[^/?#@\s]+(/[^?#@\s]*)?")
_PROJECT_PART_RE = re.compile(r"[A-Za-z0-9._-]+")
_REF_PATTERN_RE = re.compile(r"[A-Za-z0-9._/*-]{1,128}")
_MAX_REF_PATTERNS = 10


def _normalize_issuer(issuer: str) -> str:
    """Strip exactly one trailing slash, the comparison form used for the allow-list."""
    return issuer[:-1] if issuer.endswith("/") else issuer


def _external_oidc_allowed_issuers() -> List[str]:
    return [_normalize_issuer(i.strip()) for i in EXTERNAL_OIDC_ALLOWED_ISSUERS.split(",") if i.strip()]


class ExternalOidcStrategy(_OidcStrategy):
    """external-oidc: Forgejo trusts an issuer named in spec.oidc.issuer (GitLab first) directly,
    like github-oidc, but the issuer is per CR and must be on the operator's allow-list (fails
    closed when the list is empty). Always exactly one project; never repoNames, never org-wide.
    Claim rules come from OIDC_PRESETS, not from the CR, so a CR cannot widen them."""

    name = "external-oidc"
    expected_repo_provider = "gitlab"
    bind_issuer = True

    def _access_spec(self, spec):
        # A GitLab group path (possibly nested, "a/b") is not a Forgejo org name, so the
        # package access team is created in spec.org, the Forgejo org that receives the packages.
        # The claim rules, not this team's repo, are what pin the integration to one project.
        # The team name is derived from the full GitLab path: acme/api and other/api must not share.
        return replace(spec, repo_org=spec.org,
                       access_team_name=external_team_name(spec.access_level, spec.repo_org, spec.repo_name))

    def _validate(self, spec: IntegrationSpec) -> None:
        if not spec.oidc_issuer:
            raise RuntimeError("authStrategy 'external-oidc' requires spec.oidc.issuer")
        if _normalize_issuer(spec.oidc_issuer) not in _external_oidc_allowed_issuers():
            raise RuntimeError("issuer not on the allow-list")
        if not _ISSUER_RE.fullmatch(spec.oidc_issuer) or len(spec.oidc_issuer) > 256:
            raise RuntimeError("spec.oidc.issuer must be an https:// URL without query, fragment or userinfo")
        if spec.oidc_preset not in OIDC_PRESETS:
            raise RuntimeError(f"unknown spec.oidc.preset {spec.oidc_preset!r}. Choices: {', '.join(OIDC_PRESETS)}")
        if spec.repo_names or not spec.repo_name:
            raise RuntimeError(
                "authStrategy 'external-oidc' needs exactly one project: set spec.repoOrg + "
                "spec.repoName, not spec.repoNames or org-wide"
            )
        parts = [*spec.repo_org.split("/"), spec.repo_name]
        if not all(_PROJECT_PART_RE.fullmatch(p) for p in parts):
            raise RuntimeError("spec.repoOrg/spec.repoName may only contain [A-Za-z0-9._-] (repoOrg: / between groups)")
        if spec.oidc_delivery not in AUDIENCE_DELIVERY:
            raise RuntimeError(
                f"unknown spec.oidc.delivery {spec.oidc_delivery!r}. Choices: {', '.join(AUDIENCE_DELIVERY)}"
            )
        patterns = spec.oidc_ref_patterns or []
        if len(patterns) > _MAX_REF_PATTERNS or not all(_REF_PATTERN_RE.fullmatch(p) for p in patterns):
            raise RuntimeError(
                f"spec.oidc.refPatterns: at most {_MAX_REF_PATTERNS} entries of [A-Za-z0-9._/*-], 1-128 chars"
            )

    def _issuer_and_claims(self, spec: IntegrationSpec):
        preset = OIDC_PRESETS[spec.oidc_preset]
        claims = [("--claim-eq", f"{preset.project_claim}={spec.repo_org}/{spec.repo_name}")]
        if spec.oidc_require_protected_ref:
            claims.append(("--claim-eq", f"{preset.protected_ref_claim}={preset.protected_ref_value}"))
        # Forgejo has no repeatable OR for a glob on one claim, but --claim-glob-in takes a
        # comma list (the same flag forgejo-oidc uses for several repos). Patterns never contain
        # a comma (validated above). Several patterns are therefore ONE rule that matches any of
        # them; one pattern uses the plain --claim-glob. Sorted and de-duplicated so that a
        # reordered list is not reported as a rule change.
        patterns = sorted(dict.fromkeys(spec.oidc_ref_patterns or []))
        if len(patterns) == 1:
            claims.append(("--claim-glob", f"{preset.ref_claim}={patterns[0]}"))
        elif patterns:
            claims.append(("--claim-glob-in", f"{preset.ref_claim}={','.join(patterns)}"))
        return _normalize_issuer(spec.oidc_issuer), claims

    def provision(self, spec):
        # Before the bot account or anything else is touched: a refused issuer changes nothing.
        self._validate(spec)
        steps, audience, read_audience = super().provision(spec)
        steps.append(deliver_audience(spec, audience, read_audience))
        return steps, audience, read_audience


STRATEGIES = {
    cls.name: cls()
    for cls in (ClientSecretStrategy, StaticTokenStrategy, SignedJwtStrategy, GithubOidcStrategy,
                ForgejoOidcStrategy, ExternalOidcStrategy)
}


DELETE_ANNOTATION = "ci.itl.io/delete-requested"


def revoke_integration(cr):
    """Real revocation for a CR the portal marked for deletion - deleting only the CR would
    leave CI access fully working (the bot stays on its team, and Forgejo's Authorized
    Integration has no delete API at all). So: remove the bot from every team in its orgs,
    disable its login (which also makes the dormant Authorized Integration useless - it can
    only ever authenticate AS this bot), delete its Keycloak client if it has one, then
    delete the CR itself. Each step tolerates "already gone", so a retry after a partial
    failure finishes the job."""
    name = cr["metadata"]["name"]
    spec = cr["spec"]
    username = spec["forgejoUsername"]
    steps = []
    for org in sorted({spec.get("org"), spec.get("repoOrg")} - {None, ""}):
        try:
            _, teams = http("GET", f"{FORGEJO_BASE}/api/v1/orgs/{org}/teams?limit=50",
                            auth=(FORGEJO_ADMIN_USER, FORGEJO_ADMIN_PASS))
        except RuntimeError as e:
            if "HTTP 404" in str(e):
                continue  # org only exists on the repo provider, not in Forgejo
            raise
        for team in teams or []:
            try:
                http("DELETE", f"{FORGEJO_BASE}/api/v1/teams/{team['id']}/members/{username}",
                     auth=(FORGEJO_ADMIN_USER, FORGEJO_ADMIN_PASS))
                steps.append(f"removed {username} from {org}/{team['name']}")
            except RuntimeError as e:
                if "HTTP 404" not in str(e):
                    raise
    if _get_user(username) is not None:
        _set_user_login(username, allowed=False)
        steps.append(f"disabled bot account {username}")
    if spec.get("authStrategy", "client-secret") in ("client-secret", "signed-jwt"):
        client_id = spec["clientId"]
        kubectl("delete", "keycloakoidcclient", client_id, "-n", KEYCLOAK_NAMESPACE, "--ignore-not-found")
        kubectl("delete", "secret", f"{client_id}-client-secret", "-n", KEYCLOAK_NAMESPACE, "--ignore-not-found")
        steps.append(f"deleted Keycloak client {client_id}")
    if spec.get("authStrategy") == "static" and (spec.get("staticCredential") or {}).get("secretName"):
        static = spec["staticCredential"]
        kubectl("delete", "secret", static["secretName"], "-n", static.get("secretNamespace", "argocd"),
                "--ignore-not-found")
        steps.append(f"deleted Argo CD credential {static['secretName']}")
    kubectl("delete", "ciintegration", name, "-n", CR_NAMESPACE, "--ignore-not-found")
    steps.append("deleted CIIntegration")
    print(f"[{name}] REVOKED: " + " | ".join(steps))


def reconcile(cr):
    name = cr["metadata"]["name"]
    if (cr["metadata"].get("annotations") or {}).get(DELETE_ANNOTATION) == "true":
        revoke_integration(cr)
        return
    raw_spec = cr["spec"]
    auth_strategy_name = raw_spec.get("authStrategy", "client-secret")
    if auth_strategy_name not in STRATEGIES:
        raise RuntimeError(f"Unknown authStrategy {auth_strategy_name!r}. Choices: {', '.join(STRATEGIES)}")

    repo_name = raw_spec.get("repoName")
    repo_names = raw_spec.get("repoNames")
    if repo_name and repo_names:
        raise RuntimeError(
            f"[{name}] spec.repoName and spec.repoNames are mutually exclusive - set one "
            "(single repo), the other (explicit multi-repo list), or neither (org-wide)."
        )

    signed_jwt = raw_spec.get("signedJwt", {})
    oidc = raw_spec.get("oidc") or {}
    spec = IntegrationSpec(
        client_id=raw_spec["clientId"],
        username=raw_spec["forgejoUsername"],
        org=raw_spec["org"],
        team=raw_spec.get("teamName", "ci-publishers"),
        access_level=raw_spec.get("accessLevel", "write"),
        scope=raw_spec.get("scope", "write:package"),
        repo_provider=raw_spec["repoProvider"],
        repo_org=raw_spec["repoOrg"],
        repo_name=repo_name,
        repo_names=repo_names,
        skip_read_access=raw_spec.get("skipReadAccess", False),
        configure_github=raw_spec.get("configureGithub", False),
        configure_forgejo=raw_spec.get("configureForgejo", False),
        signed_jwt_cert_secret_name=signed_jwt.get("certSecretName"),
        signed_jwt_cert_secret_key=signed_jwt.get("certSecretKey", "tls.crt"),
        oidc_issuer=oidc.get("issuer"),
        oidc_preset=oidc.get("preset", "gitlab"),
        oidc_require_protected_ref=oidc.get("requireProtectedRef", True),
        oidc_ref_patterns=oidc.get("refPatterns"),
        oidc_delivery=oidc.get("delivery", "manual"),
        cr_name=name,
        status_audiences=(cr.get("status") or {}).get("audiences"),
        static_secret_namespace=(raw_spec.get("staticCredential") or {}).get("secretNamespace", "argocd"),
        static_secret_name=(raw_spec.get("staticCredential") or {}).get("secretName"),
        static_repo_url=(raw_spec.get("staticCredential") or {}).get("repoURL"),
    )

    strategy = STRATEGIES[auth_strategy_name]
    steps, audience, read_audience = strategy.provision(spec)

    print(f"[{name}] ({spec.repo_provider}:{spec.repo_org}/{spec.repo_scope_label}) " + " | ".join(steps))
    patch_status(name, "Ready", "; ".join(steps), audience=audience, read_audience=read_audience)


def main():
    raw = kubectl("get", "ciintegrations", "-n", CR_NAMESPACE, "-o", "json")
    items = json.loads(raw)["items"]
    if not items:
        print("No CIIntegration resources found, nothing to do")
        return

    failures = 0
    for cr in items:
        name = cr["metadata"]["name"]
        try:
            reconcile(cr)
        except Exception as e:  # noqa: BLE001 - one CR's failure must not stop the rest
            failures += 1
            print(f"[{name}] FAILED: {e}", file=sys.stderr)
            try:
                patch_status(name, "Failed", str(e))
            except Exception as patch_err:  # noqa: BLE001
                print(f"[{name}] also failed to patch status: {patch_err}", file=sys.stderr)

    if failures:
        sys.exit(1)


if __name__ == "__main__":
    main()
