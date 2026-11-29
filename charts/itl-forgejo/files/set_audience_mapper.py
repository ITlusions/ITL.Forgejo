"""Set the hardcoded-audience protocol mapper on a Keycloak client.

One-time step: Forgejo's Authorized Integration model auto-generates an `aud` value and
requires the external issuer's token to carry it exactly (see
forgejo-authorized-integration-job.yaml). The KeycloakOIDCClient CRD this chart otherwise uses
has no protocolMappers field, so this has to go through Keycloak's Admin REST API directly.

Authenticates with a dedicated bootstrap-admin service account (see
ciIntegrationDefaults.adminSecretName in values.yaml for how it's created). Two other
credentials were tried and ruled out by direct testing first: the Keycloak Operator's own
`<keycloak-cr-name>-admin` Secret authenticates fine but its token only ever carries scope
"profile email" - neither Admin REST API (classic or the client-admin-api:v2 preview feature)
accepts that, on any path, though the Operator itself somehow still uses this same secret
successfully; and `<keycloak-cr-name>-initial-admin`'s stored password no longer matches
Keycloak's actual one (`invalid_grant`). A `kc.sh bootstrap-admin service` account's token
carries scope "profile email kc-admin-api" instead, which both Admin APIs do accept.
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
TARGET_CLIENT_ID = os.environ["TARGET_CLIENT_ID"]
AUDIENCE_CLAIM_VALUE = os.environ["AUDIENCE_CLAIM_VALUE"]
SOURCE_CREATOR = os.environ["SOURCE_CREATOR"]

MAPPER_NAME = "forgejo-audience"
# Keycloak client attributes have no schema - this records provenance (who/what provisioned
# this client) directly on the client, visible in the admin console without cross-referencing
# this chart's values.yaml or git history. The KeycloakOIDCClient CRD has no `attributes`
# field at all (confirmed against its schema), so - like the audience mapper above - this has
# to go through the Admin REST API rather than the CRD.
SOURCE_CREATOR_ATTR = "source-creator"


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
    # Same realm ("master"), grant type and credential source as the Keycloak Operator's own
    # getAdminClient() - see services/auth/method/oauth2.go research notes.
    _, body = http(
        "POST", f"{KEYCLOAK_URL}/realms/master/protocol/openid-connect/token",
        body={"grant_type": "client_credentials", "client_id": ADMIN_CLIENT_ID, "client_secret": ADMIN_CLIENT_SECRET},
        form=True,
    )
    return body["access_token"]


def admin(method, path, token, body=None):
    return http(method, f"{KEYCLOAK_URL}/admin/realms/{REALM}{path}", token=token, body=body)


def main():
    token = get_admin_token()

    _, clients = admin("GET", f"/clients?clientId={TARGET_CLIENT_ID}", token)
    if not clients:
        print(f"FAILED: client {TARGET_CLIENT_ID!r} does not exist in realm {REALM!r}", file=sys.stderr)
        sys.exit(1)
    client = clients[0]
    client_uuid = client["id"]

    attributes = client.get("attributes") or {}
    if attributes.get(SOURCE_CREATOR_ATTR) != SOURCE_CREATOR:
        attributes[SOURCE_CREATOR_ATTR] = SOURCE_CREATOR
        client["attributes"] = attributes
        admin("PUT", f"/clients/{client_uuid}", token, body=client)
        print(f"Set {SOURCE_CREATOR_ATTR}={SOURCE_CREATOR!r} on {TARGET_CLIENT_ID!r}")

    _, mappers = admin("GET", f"/clients/{client_uuid}/protocol-mappers/models", token)
    existing = next((m for m in mappers if m["name"] == MAPPER_NAME), None)

    payload = {
        "name": MAPPER_NAME,
        "protocol": "openid-connect",
        "protocolMapper": "oidc-audience-mapper",
        "config": {
            "included.client.audience": "",
            "included.custom.audience": AUDIENCE_CLAIM_VALUE,
            "access.token.claim": "true",
            "id.token.claim": "false",
            "introspection.token.claim": "true",
        },
    }

    if existing is None:
        admin("POST", f"/clients/{client_uuid}/protocol-mappers/models", token, body=payload)
        print(f"Created audience mapper on {TARGET_CLIENT_ID!r} -> aud={AUDIENCE_CLAIM_VALUE!r}")
    elif existing["config"].get("included.custom.audience") != AUDIENCE_CLAIM_VALUE:
        payload["id"] = existing["id"]
        admin("PUT", f"/clients/{client_uuid}/protocol-mappers/models/{existing['id']}", token, body=payload)
        print(f"Updated audience mapper on {TARGET_CLIENT_ID!r} -> aud={AUDIENCE_CLAIM_VALUE!r}")
    else:
        print("Audience mapper already correct")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # noqa: BLE001 - top-level job entrypoint, surface any failure clearly
        print(f"FAILED: {e}", file=sys.stderr)
        sys.exit(1)
