"""Set up ONE realm client-scope, shared by the two packageReadAccess Keycloak clients, that
carries a custom claim + audience mapper matched by exactly ONE Forgejo Authorized Integration.

This replaces the original design of one audience mapper directly on each client (CI and
human) feeding two separate azp-keyed Authorized Integrations - see
docs/1-ci-integrations/1.2-security.md ("--claim-eq is generic" / "Going forward") for why: two
clients are still required (client_credentials needs confidential, DIRECT_GRANT/DEVICE for
humans needs public - these grant types can't share one client), but there's no reason they
each need their own Authorized Integration too, once the claim match doesn't depend on `azp`.

Admin token: `ci-bootstrap-admin-secret` (ciIntegrationDefaults.adminSecretName), not the Operator's own
`<cr-name>-admin` secret, whose tokens carry no scope the Keycloak Admin REST API accepts.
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
AUDIENCE_CLAIM_VALUE = os.environ["AUDIENCE_CLAIM_VALUE"]
CI_CLIENT_ID = os.environ["CI_CLIENT_ID"]
HUMAN_CLIENT_ID = os.environ["HUMAN_CLIENT_ID"]

CLAIM_MAPPER_NAME = "forgejo-scope-claim"
AUDIENCE_MAPPER_NAME = "forgejo-audience"  # the name the per-client audience mapper used on
# each client before this migration - deleting it below (not just leaving it) is what neuters
# the old per-client Authorized Integrations: without this mapper, no token from either client
# can ever produce the `aud` those old integrations require again. Their Forgejo DB rows are
# still there (no CLI delete exists - see docs/1-ci-integrations/1.2-security.md), but they're
# permanently unmatchable, same as the POC's orphan.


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
            "description": "Shared optional scope for packageReadAccess - carries the claim+audience both clients' Authorized Integration matches on",
        })
        _, scopes = admin("GET", "/client-scopes", token)
        existing = next(s for s in scopes if s["name"] == SCOPE_NAME)
        print(f"Created client-scope {SCOPE_NAME!r}")
    return existing["id"]


def ensure_mapper(token, scope_id, name, mapper_type, config):
    _, mappers = admin("GET", f"/client-scopes/{scope_id}/protocol-mappers/models", token)
    existing = next((m for m in mappers if m["name"] == name), None)
    payload = {"name": name, "protocol": "openid-connect", "protocolMapper": mapper_type, "config": config}
    if existing is None:
        admin("POST", f"/client-scopes/{scope_id}/protocol-mappers/models", token, body=payload)
        print(f"Added mapper {name!r} to scope {SCOPE_NAME!r}")
    elif existing["config"] != config:
        payload["id"] = existing["id"]
        admin("PUT", f"/client-scopes/{scope_id}/protocol-mappers/models/{existing['id']}", token, body=payload)
        print(f"Updated mapper {name!r} on scope {SCOPE_NAME!r}")
    else:
        print(f"Mapper {name!r} already correct")


def attach_optional(token, client_id, scope_id):
    _, clients = admin("GET", f"/clients?clientId={client_id}", token)
    if not clients:
        print(f"FAILED: client {client_id!r} does not exist in realm {REALM!r}", file=sys.stderr)
        sys.exit(1)
    client_uuid = clients[0]["id"]
    _, optional = admin("GET", f"/clients/{client_uuid}/optional-client-scopes", token)
    if any(s["name"] == SCOPE_NAME for s in optional):
        print(f"Scope {SCOPE_NAME!r} already optional on {client_id!r}")
        return client_uuid
    admin("PUT", f"/clients/{client_uuid}/optional-client-scopes/{scope_id}", token)
    print(f"Attached scope {SCOPE_NAME!r} as optional on {client_id!r}")
    return client_uuid


def delete_old_audience_mapper(token, client_uuid, client_id):
    """Removes the pre-migration per-client audience mapper that used to be added
    directly on this client - see AUDIENCE_MAPPER_NAME above for why this is deliberate, not a
    bug."""
    _, mappers = admin("GET", f"/clients/{client_uuid}/protocol-mappers/models", token)
    existing = next((m for m in mappers if m["name"] == AUDIENCE_MAPPER_NAME), None)
    if existing is None:
        print(f"No old per-client audience mapper on {client_id!r} (already cleaned up or never existed)")
        return
    admin("DELETE", f"/clients/{client_uuid}/protocol-mappers/models/{existing['id']}", token)
    print(f"Deleted old per-client audience mapper on {client_id!r} - its old Authorized Integration can no longer be matched")


def main():
    token = get_admin_token()
    scope_id = ensure_client_scope(token)

    ensure_mapper(token, scope_id, CLAIM_MAPPER_NAME, "oidc-hardcoded-claim-mapper", {
        "claim.name": CLAIM_NAME,
        "claim.value": CLAIM_VALUE,
        "jsonType.label": "String",
        "access.token.claim": "true",
        "id.token.claim": "false",
        "userinfo.token.claim": "false",
        "introspection.token.claim": "true",
    })
    ensure_mapper(token, scope_id, AUDIENCE_MAPPER_NAME, "oidc-audience-mapper", {
        "included.client.audience": "",
        "included.custom.audience": AUDIENCE_CLAIM_VALUE,
        "access.token.claim": "true",
        "id.token.claim": "false",
        "introspection.token.claim": "true",
    })

    for client_id in (CI_CLIENT_ID, HUMAN_CLIENT_ID):
        client_uuid = attach_optional(token, client_id, scope_id)
        delete_old_audience_mapper(token, client_uuid, client_id)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # noqa: BLE001 - top-level job entrypoint, surface any failure clearly
        print(f"FAILED: {e}", file=sys.stderr)
        sys.exit(1)
