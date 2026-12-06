"""Adds a purely COSMETIC, audit-only claim to packageReadAccess's existing shared Authorized
Integration - NOT a real access restriction.

Forgejo's own permission model has exactly one scope for every package type
(models/auth/access_token_scope.go confirms there is no read:container/read:pypi/read:helm -
see docs/1-ci-integrations/1.2-security.md). A token carrying this claim still works against
every package type read:package already covers - PyPI, container/Docker, Helm/OCI, generic -
nothing about this claim is checked by Forgejo's own authorization. Its only purpose is showing
up in Keycloak/Forgejo logs and the resulting access token so a later audit can see what a
token was ISSUED FOR, not what it is actually restricted to.

Attaches to the SAME shared client-scope the real read:package Authorized Integration already
matches on (packageReadAccess.scopeName) - this is a second, independent optional client-scope,
not a second Authorized Integration, so it adds a claim to the same token without creating a
second thing Forgejo has to trust.
"""

import json
import os
import sys
import urllib.error
import urllib.request

KEYCLOAK_URL = os.environ["KEYCLOAK_URL"].rstrip("/")
REALM = os.environ["KEYCLOAK_REALM"]
ADMIN_CLIENT_ID = os.environ["ADMIN_CLIENT_ID"]
ADMIN_CLIENT_SECRET = os.environ["ADMIN_CLIENT_SECRET"]
SCOPE_NAME = os.environ["SCOPE_NAME"]
CLAIM_NAME = os.environ["CLAIM_NAME"]
CLAIM_VALUE = os.environ["CLAIM_VALUE"]
CLIENT_ID = os.environ["CLIENT_ID"]

CLAIM_MAPPER_NAME = "package-type-audit-claim"


def http(method, url, token=None, body=None, form=False):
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
    try:
        with urllib.request.urlopen(req) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"{method} {url} -> HTTP {e.code}: {e.read().decode(errors='replace')}") from None


def get_admin_token():
    _, body = http(
        "POST", f"{KEYCLOAK_URL}/realms/master/protocol/openid-connect/token",
        body={"grant_type": "client_credentials", "client_id": ADMIN_CLIENT_ID, "client_secret": ADMIN_CLIENT_SECRET},
        form=True,
    )
    return body["access_token"]


def admin(method, path, token, body=None):
    return http(method, f"{KEYCLOAK_URL}/admin/realms/{REALM}{path}", token=token, body=body)


def ensure_client_scope(token):
    _, scopes = admin("GET", "/client-scopes", token)
    existing = next((s for s in scopes if s["name"] == SCOPE_NAME), None)
    if existing is None:
        admin("POST", "/client-scopes", token, body={
            "name": SCOPE_NAME, "protocol": "openid-connect",
            "description": "Audit-only label (NOT an access restriction - Forgejo does not check this claim)",
        })
        _, scopes = admin("GET", "/client-scopes", token)
        existing = next(s for s in scopes if s["name"] == SCOPE_NAME)
        print(f"Created client-scope {SCOPE_NAME!r}")
    return existing["id"]


def ensure_mapper(token, scope_id):
    config = {
        "claim.name": CLAIM_NAME,
        "claim.value": CLAIM_VALUE,
        "jsonType.label": "String",
        "access.token.claim": "true",
        "id.token.claim": "false",
        "userinfo.token.claim": "false",
        "introspection.token.claim": "true",
    }
    _, mappers = admin("GET", f"/client-scopes/{scope_id}/protocol-mappers/models", token)
    existing = next((m for m in mappers if m["name"] == CLAIM_MAPPER_NAME), None)
    payload = {"name": CLAIM_MAPPER_NAME, "protocol": "openid-connect", "protocolMapper": "oidc-hardcoded-claim-mapper", "config": config}
    if existing is None:
        admin("POST", f"/client-scopes/{scope_id}/protocol-mappers/models", token, body=payload)
        print(f"Added mapper {CLAIM_MAPPER_NAME!r} ({CLAIM_NAME}={CLAIM_VALUE!r}) to scope {SCOPE_NAME!r}")
    elif existing["config"] != config:
        payload["id"] = existing["id"]
        admin("PUT", f"/client-scopes/{scope_id}/protocol-mappers/models/{existing['id']}", token, body=payload)
        print(f"Updated mapper {CLAIM_MAPPER_NAME!r} on scope {SCOPE_NAME!r}")
    else:
        print(f"Mapper {CLAIM_MAPPER_NAME!r} already correct")


def attach_optional(token, scope_id):
    _, clients = admin("GET", f"/clients?clientId={CLIENT_ID}", token)
    if not clients:
        print(f"FAILED: client {CLIENT_ID!r} does not exist in realm {REALM!r}", file=sys.stderr)
        sys.exit(1)
    client_uuid = clients[0]["id"]
    _, optional = admin("GET", f"/clients/{client_uuid}/optional-client-scopes", token)
    if any(s["name"] == SCOPE_NAME for s in optional):
        print(f"Scope {SCOPE_NAME!r} already optional on {CLIENT_ID!r}")
        return
    admin("PUT", f"/clients/{client_uuid}/optional-client-scopes/{scope_id}", token)
    print(f"Attached scope {SCOPE_NAME!r} as optional on {CLIENT_ID!r}")


def main():
    token = get_admin_token()
    scope_id = ensure_client_scope(token)
    ensure_mapper(token, scope_id)
    attach_optional(token, scope_id)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # noqa: BLE001 - top-level job entrypoint, surface any failure clearly
        print(f"FAILED: {e}", file=sys.stderr)
        sys.exit(1)
