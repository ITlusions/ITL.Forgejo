"""Reconciles every CIIntegration custom resource in CR_NAMESPACE.

Runs on a schedule (ci-integration-reconciler-cronjob.yaml), not on a live watch - see
docs/1-ci-integrations/1.4-onboarding-crd.md for why that tradeoff was made. Each CR gets the same
five idempotent steps the ciIntegrations values.yaml list drives via Helm hooks (see
forgejo-bot-account-job.yaml, keycloak-ci-client.yaml, seed-ci-bot-membership-job.yaml,
forgejo-authorized-integration-job.yaml, keycloak-audience-mapper-job.yaml) - this script is
the CRD-driven path to the exact same end state, kept deliberately self-contained (duplicates
rather than imports the small Keycloak Admin REST helpers from set_audience_mapper.py) so a
single file can be read top to bottom to see everything one reconcile pass does.

One CR's failure is caught and recorded in its own .status, never allowed to stop the rest.

Only one step still needs `kubectl exec` into the Forgejo pod: ensure_authorized_integration's
`create-authorized-integration` CLI command, which has no REST equivalent. Everything else,
including ensure_bot_account, goes through Forgejo's own Admin REST API instead - this does
not reduce what FORGEJO_ADMIN_USER/PASS is allowed to do (Forgejo's permission model has no
narrower "can create users" role than site admin either way), it just gets those calls onto
Forgejo's own audit/activity log instead of an untraced shell command, and off the `pods/exec`
RBAC grant this ServiceAccount still needs anyway for the one CLI-only step.
"""

import json
import os
import re
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.request
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, timezone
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
# scope) or fine-grained PAT with Secrets:write on the target repos. Never required just to
# reconcile CRs that don't opt into this.
GITHUB_TOKEN_SECRET_NAME = os.environ.get("GITHUB_TOKEN_SECRET_NAME", "")
# "exec" (default) calls `forgejo admin ...` directly via kubectl exec - this ServiceAccount's
# own pods/exec RBAC grant. "shim" instead POSTs to the exec-shim Service (see
# files/exec_shim.py / templates/exec-hardening/shim.yaml) - this ServiceAccount then needs no
# K8s exec RBAC at all, see execHardening in values.yaml.
EXEC_STRATEGY = os.environ.get("EXEC_STRATEGY", "exec")
EXEC_SHIM_URL = os.environ.get("EXEC_SHIM_URL", "")
EXEC_SHIM_TOKEN = read_secret_file("/var/run/secrets/exec-shim/token", default="")

FORGEJO_BASE = f"http://{FORGEJO_RELEASE_NAME}-http.{FORGEJO_NAMESPACE}.svc.cluster.local:3000"
MAPPER_NAME = "forgejo-audience"


def kubectl(*args, input=None):
    result = subprocess.run(["kubectl", *args], input=input, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"kubectl {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout


def forgejo_exec(*args):
    return kubectl("exec", "-n", FORGEJO_NAMESPACE, f"deploy/{FORGEJO_RELEASE_NAME}", "--", *args)


def exec_shim_call(path, body):
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {EXEC_SHIM_TOKEN}"}
    req = urllib.request.Request(
        f"{EXEC_SHIM_URL}{path}", data=json.dumps(body).encode(), headers=headers, method="POST"
    )
    try:
        with urllib.request.urlopen(req) as resp:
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
        with urllib.request.urlopen(req) as resp:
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


def ensure_bot_account(username):
    # REST (Admin API), not kubectl exec + CLI - this account's own password is never used (it
    # only ever authenticates via the Authorized Integration, see ensure_authorized_integration
    # below), so a plain POST with a throwaway random password is equivalent to
    # --random-password, but shows up in Forgejo's own audit/activity log tied to the real
    # FORGEJO_ADMIN_USER identity instead of an untraced shell command. Still requires
    # FORGEJO_ADMIN_USER to be a site admin either way - Forgejo's permission model doesn't
    # offer a narrower "can create users" role, so this doesn't reduce what that account can
    # do, only moves this one call off exec.
    _, users = http("GET", f"{FORGEJO_BASE}/api/v1/admin/users?limit=50",
                     auth=(FORGEJO_ADMIN_USER, FORGEJO_ADMIN_PASS))
    if any(u["login"] == username for u in users or []):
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
    with urllib.request.urlopen(req):
        pass
    return f"Installed signed-JWT certificate on {client_id}"


def ensure_team_membership(org, team, username):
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
            body={"name": team, "permission": "read", "includes_all_repositories": True,
                  "units_map": {"repo.packages": "write"}},
        )
        team_id = created["id"]

    http("PUT", f"{FORGEJO_BASE}/api/v1/teams/{team_id}/members/{username}",
         auth=(FORGEJO_ADMIN_USER, FORGEJO_ADMIN_PASS))
    return f"{username} is a member of {org}/{team} (id {team_id})"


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


def ensure_oidc_authorized_integration(client_id, username, scope, issuer, claim_rules):
    # github-oidc/forgejo-oidc: no Keycloak client at all - Forgejo validates the external
    # issuer's own JWT directly (live.well-known/openid-configuration + jwks_uri discovery per
    # issuer, confirmed live against this instance's docs/source this session - see
    # docs/1-ci-integrations/1.9-signed-jwt-auth.md's "External-OIDC" section). claim_rules is
    # a list of (flag, "claim=value") tuples, e.g. [("--claim-eq", "repository=org/repo")] for
    # github-oidc or [("--claim-glob", "sub=repo:org/repo:*")] for forgejo-oidc - the caller
    # picks the right claim shape for the issuer, this function is issuer-agnostic.
    cm_name = f"ciintegration-{client_id}-oidc-audience"
    if _exists("configmap", cm_name, KEYCLOAK_NAMESPACE):
        audience = kubectl("get", "configmap", cm_name, "-n", KEYCLOAK_NAMESPACE,
                            "-o", "jsonpath={.data.audience}").strip()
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
        kubectl("create", "configmap", cm_name, "-n", KEYCLOAK_NAMESPACE, f"--from-literal=audience={audience}")
        return audience, f"created OIDC Authorized Integration via shim (issuer={issuer}), audience={audience}"

    output = forgejo_exec(*args)
    match = re.search(r'"audience":\s*"([^"]+)"', output)
    if not match:
        raise RuntimeError(f"could not parse 'audience' from create-authorized-integration output: {output!r}")
    audience = match.group(1)

    kubectl("create", "configmap", cm_name, "-n", KEYCLOAK_NAMESPACE, f"--from-literal=audience={audience}")
    return audience, f"created OIDC Authorized Integration (issuer={issuer}), audience={audience}"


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
    # See set_audience_mapper.py's SOURCE_CREATOR_ATTR comment - same attribute, same reason
    # (the KeycloakOIDCClient CRD has no attributes field), set here instead for CRD-driven
    # integrations since this script already holds the richer repoProvider/repoOrg/repoName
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


def _gh_secrets_set(repo_org, repo_name, name_value_pairs):
    # Shared by every configureGithub path (client-secret's KEYCLOAK_CI_CLIENT_ID/SECRET and
    # signed-jwt's KEYCLOAK_CI_SIGNING_KEY below) - one tested gh CLI code path, not duplicated
    # per auth strategy. Uses the gh CLI itself (not a hand-rolled REST call) specifically so
    # GitHub's required client-side libsodium sealing of secret values is handled by gh, not
    # reimplemented here.
    if not GITHUB_TOKEN_SECRET_NAME:
        raise RuntimeError(
            "spec.configureGithub is true but GITHUB_TOKEN_SECRET_NAME is not set - see "
            "ciIntegrationDefaults.githubTokenSecretName in values.yaml"
        )
    gh_token = read_secret_key(GITHUB_TOKEN_SECRET_NAME, FORGEJO_NAMESPACE, "token")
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


def _exists(kind, name, namespace):
    result = subprocess.run(["kubectl", "get", kind, name, "-n", namespace],
                             capture_output=True, text=True)
    return result.returncode == 0


def patch_status(name, phase, message, audience=None):
    status = {"phase": phase, "message": message,
              "lastReconcileTime": datetime.now(timezone.utc).isoformat()}
    if audience:
        status["audience"] = audience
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
    scope: str
    repo_provider: str
    repo_org: str
    repo_name: str
    configure_github: bool
    configure_forgejo: bool
    signed_jwt_cert_secret_name: Optional[str]
    signed_jwt_cert_secret_key: str

    @property
    def source_creator(self) -> str:
        return f"{self.repo_provider}:{self.repo_org}/{self.repo_name}"

    def check_configure_provider(self, flag_name: str, expected_provider: str) -> None:
        if self.repo_provider != expected_provider:
            raise RuntimeError(
                f"spec.{flag_name} is true but spec.repoProvider is {self.repo_provider!r}, "
                f"not {expected_provider!r}"
            )


class CIAuthStrategy(ABC):
    """One `authStrategy` value's complete behavior - replaces what used to be `if/elif
    auth_strategy == ...` branches scattered through reconcile() with one polymorphic call per
    CR. Applies to the CIIntegration CRD/reconciler path specifically - the values.yaml
    ciIntegrations list's own Helm-templated equivalent (keycloak-client-job.yaml/
    signed-jwt-cert-job.yaml) is Go-template logic in YAML, not Python, and isn't refactored
    here; it keeps its own `{{- if eq $authStrategy ... }}` branching as-is.
    """

    @property
    @abstractmethod
    def name(self) -> str:
        """The exact `spec.authStrategy` string this class handles."""

    @abstractmethod
    def provision(self, spec: IntegrationSpec) -> Tuple[List[str], Optional[str]]:
        """Does everything this strategy needs for one CIIntegration CR - bot account,
        Keycloak client (or none, for the OIDC strategies), Authorized Integration, and the
        configureGithub/configureForgejo secret-handoff if requested. Returns
        (steps, audience): steps is the list of human-readable status strings reconcile()
        joins into the CR's .status.message; audience is the Forgejo-generated `aud` value for
        .status.audience, or None if this strategy never got far enough to have one.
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
        steps = [ensure_bot_account(spec.username)]
        steps.append(ensure_keycloak_client(spec.client_id, spec.repo_provider, spec.repo_org, spec.repo_name, self.name))
        steps.append(ensure_team_membership(spec.org, spec.team, spec.username))
        audience, step = ensure_authorized_integration(spec.client_id, spec.username, spec.scope)
        steps.append(step)
        steps.append(ensure_audience_mapper(spec.client_id, audience, spec.source_creator))

        if spec.configure_github:
            spec.check_configure_provider("configureGithub", "github")
            steps.append(ensure_github_secrets(spec.client_id, spec.repo_org, spec.repo_name))
        elif spec.configure_forgejo:
            spec.check_configure_provider("configureForgejo", "forgejo")
            steps.append(ensure_forgejo_secrets(spec.client_id, spec.repo_org, spec.repo_name))

        return steps, audience

    def cleanup(self, spec):
        _no_authorized_integration_cleanup(self.name)


class SignedJwtStrategy(CIAuthStrategy):
    name = "signed-jwt"

    def provision(self, spec):
        steps = [ensure_bot_account(spec.username)]
        steps.append(ensure_keycloak_client(spec.client_id, spec.repo_provider, spec.repo_org, spec.repo_name, self.name))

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

        steps.append(ensure_team_membership(spec.org, spec.team, spec.username))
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
                steps.append(ensure_github_signing_key(spec.repo_org, spec.repo_name, generated_private_key_pem))
            else:
                steps.append(ensure_forgejo_signing_key(spec.repo_org, spec.repo_name, generated_private_key_pem))
            generated_private_key_pem = None  # discarded immediately after its one use

        return steps, audience

    def cleanup(self, spec):
        _no_authorized_integration_cleanup(self.name)


class _OidcStrategy(CIAuthStrategy):
    """Shared shape of github-oidc/forgejo-oidc: no Keycloak client, no secret, no keypair -
    the CI side's own ambient token is presented straight to Forgejo. See
    docs/1-ci-integrations/1.9-signed-jwt-auth.md's "External-OIDC" section for what's
    live-verified vs. not for each."""

    expected_repo_provider: str

    def _issuer_and_claims(self, spec: IntegrationSpec):
        raise NotImplementedError

    def provision(self, spec):
        if spec.configure_github or spec.configure_forgejo:
            raise RuntimeError(
                f"configureGithub/configureForgejo has no effect with authStrategy "
                f"{self.name!r} - there is no secret or keypair to write anywhere for an OIDC "
                f"strategy, remove the flag."
            )
        if spec.repo_provider != self.expected_repo_provider:
            raise RuntimeError(f"authStrategy {self.name!r} requires repoProvider: {self.expected_repo_provider}")

        steps = [ensure_bot_account(spec.username)]
        steps.append(ensure_team_membership(spec.org, spec.team, spec.username))
        issuer, claim_rules = self._issuer_and_claims(spec)
        audience, step = ensure_oidc_authorized_integration(
            spec.client_id, spec.username, spec.scope, issuer, claim_rules
        )
        steps.append(step)
        return steps, audience

    def cleanup(self, spec):
        _no_authorized_integration_cleanup(self.name)


class GithubOidcStrategy(_OidcStrategy):
    name = "github-oidc"
    expected_repo_provider = "github"

    def _issuer_and_claims(self, spec):
        return "https://token.actions.githubusercontent.com", [("--claim-eq", f"repository={spec.repo_org}/{spec.repo_name}")]


class ForgejoOidcStrategy(_OidcStrategy):
    name = "forgejo-oidc"
    expected_repo_provider = "forgejo"

    def _issuer_and_claims(self, spec):
        return "urn:forgejo:authorized-integrations:actions", [("--claim-glob", f"sub=repo:{spec.repo_org}/{spec.repo_name}:*")]


class MtlsStrategy(CIAuthStrategy):
    """Documented-blocked, not absent: `authStrategy: mtls` isn't in the CRD schema's enum (so
    a CR can't actually select this today), but the class exists so "this strategy exists and
    is blocked" is explicit in code, not only in docs/enum comments. See
    docs/1-ci-integrations/1.9-signed-jwt-auth.md's own mTLS section for the confirmed
    root cause: the Traefik ingress for sts.itlusions.com terminates/re-encrypts TLS, so
    Keycloak never sees a client's original certificate - an ingress-level TLSOption + CA-bundle
    change (out of scope for this chart) would be needed before this could ever work, not a
    Keycloak-side gap.
    """

    name = "mtls"
    _BLOCKED_REASON = (
        "authStrategy 'mtls' is documented-blocked, not implemented: the Traefik ingress for "
        "sts.itlusions.com terminates/re-encrypts TLS, so Keycloak never sees a client's "
        "original certificate. See docs/1-ci-integrations/1.9-signed-jwt-auth.md's mTLS "
        "section for the confirmed root cause and what an ingress-level fix would require."
    )

    def provision(self, spec):
        raise NotImplementedError(self._BLOCKED_REASON)

    def cleanup(self, spec):
        raise NotImplementedError(self._BLOCKED_REASON)


STRATEGIES = {
    cls.name: cls()
    for cls in (ClientSecretStrategy, SignedJwtStrategy, GithubOidcStrategy, ForgejoOidcStrategy, MtlsStrategy)
}


def reconcile(cr):
    name = cr["metadata"]["name"]
    raw_spec = cr["spec"]
    auth_strategy_name = raw_spec.get("authStrategy", "client-secret")
    if auth_strategy_name not in STRATEGIES:
        raise RuntimeError(f"Unknown authStrategy {auth_strategy_name!r}. Choices: {', '.join(STRATEGIES)}")

    signed_jwt = raw_spec.get("signedJwt", {})
    spec = IntegrationSpec(
        client_id=raw_spec["clientId"],
        username=raw_spec["forgejoUsername"],
        org=raw_spec["org"],
        team=raw_spec.get("teamName", "ci-publishers"),
        scope=raw_spec.get("scope", "write:package"),
        repo_provider=raw_spec["repoProvider"],
        repo_org=raw_spec["repoOrg"],
        repo_name=raw_spec["repoName"],
        configure_github=raw_spec.get("configureGithub", False),
        configure_forgejo=raw_spec.get("configureForgejo", False),
        signed_jwt_cert_secret_name=signed_jwt.get("certSecretName"),
        signed_jwt_cert_secret_key=signed_jwt.get("certSecretKey", "tls.crt"),
    )

    strategy = STRATEGIES[auth_strategy_name]
    steps, audience = strategy.provision(spec)

    print(f"[{name}] ({spec.repo_provider}:{spec.repo_org}/{spec.repo_name}) " + " | ".join(steps))
    patch_status(name, "Ready", "; ".join(steps), audience=audience)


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
