"""Idempotently ensure a Keycloak service-account client exists for CI package publishing.

Run as a Kubernetes Job (see templates/keycloak-ci-serviceaccount-job.yaml). Talks to:
  - Keycloak's Admin REST API, to create/inspect the client, its secret and its audience
    protocol mapper (the mapper is required so a client_credentials token carries the exact
    `aud` claim a Forgejo Authorized Integration matches on - Keycloak does not set that by
    default).
  - The Kubernetes API (via this pod's own in-cluster service account token), to store the
    client's id/secret in a Secret for a human to copy into GitHub Actions.

Authenticates to Keycloak as the scoped `forgejo-ci-admin` service account (client_credentials
grant, realm-management's manage-clients role only - see keycloak-admin-serviceaccount.yaml),
never as the realm's master admin.

Safety: an existing client is never modified or have its secret read/rotated on a routine run.
FORCE allows updating its mutable attributes and the audience mapper; ROTATE additionally
rotates the client secret. Both default to false and must be set deliberately.

Rotation uses Keycloak's own client secret rotation (supported and enabled by default since
26.8.0, confirmed running here: Keycloak 26.8.2) instead of a hand-rolled primary/secondary
scheme: POST .../client-secret makes the current secret the "rotated" one - still valid for
Keycloak's own grace period - and generates a new current one. The stored K8s Secret mirrors
both under `client-secret` (primary/current) and `client-secret-previous` (secondary, present
only while Keycloak still honours it), so a consumer like GitHub Actions can swap to the new
value without a hard cutover, then drop the old one once done.
"""

import json
import os
import ssl
import sys
import urllib.error
import urllib.request

KEYCLOAK_URL = os.environ["KEYCLOAK_URL"].rstrip("/")
REALM = os.environ["KEYCLOAK_REALM"]
ADMIN_CLIENT_ID = os.environ["KEYCLOAK_ADMIN_CLIENT_ID"]
ADMIN_CLIENT_SECRET = os.environ["KEYCLOAK_ADMIN_CLIENT_SECRET"]

CLIENT_ID = os.environ["CLIENT_ID"]
CLIENT_DESCRIPTION = os.environ.get("CLIENT_DESCRIPTION", "")
AUDIENCE_CLAIM_VALUE = os.environ.get("AUDIENCE_CLAIM_VALUE", "").strip()
FORCE = os.environ.get("FORCE", "false").lower() == "true"
ROTATE = os.environ.get("ROTATE", "false").lower() == "true"

K8S_NAMESPACE = os.environ["K8S_SECRET_NAMESPACE"]
K8S_SECRET_NAME = os.environ["K8S_SECRET_NAME"]

AUDIENCE_MAPPER_NAME = "ci-audience"


def http(method, url, token=None, body=None, form=False):
    """Minimal REST helper: stdlib only, no extra dependency to pip-install in the job."""
    data = None
    headers = {}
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
            location = resp.headers.get("Location")
            parsed = json.loads(raw) if raw else None
            return resp.status, parsed, location
    except urllib.error.HTTPError as e:
        raw = e.read()
        detail = raw.decode(errors="replace")
        raise RuntimeError(f"{method} {url} -> HTTP {e.code}: {detail}") from None


def get_admin_token():
    """client_credentials against the scoped forgejo-ci-admin service account, in the target
    realm itself (not master) - this client only has realm-management's manage-clients role,
    not full admin."""
    _, body, _ = http(
        "POST",
        f"{KEYCLOAK_URL}/realms/{REALM}/protocol/openid-connect/token",
        body={
            "grant_type": "client_credentials",
            "client_id": ADMIN_CLIENT_ID,
            "client_secret": ADMIN_CLIENT_SECRET,
        },
        form=True,
    )
    return body["access_token"]


def admin(method, path, token, body=None):
    return http(method, f"{KEYCLOAK_URL}/admin/realms/{REALM}{path}", token=token, body=body)


def find_client(token):
    _, body, _ = admin("GET", f"/clients?clientId={CLIENT_ID}", token)
    return body[0] if body else None


def desired_client_payload():
    return {
        "clientId": CLIENT_ID,
        "name": CLIENT_ID,
        "description": CLIENT_DESCRIPTION,
        "enabled": True,
        "protocol": "openid-connect",
        "publicClient": False,
        "clientAuthenticatorType": "client-secret",
        "standardFlowEnabled": False,
        "implicitFlowEnabled": False,
        "directAccessGrantsEnabled": False,
        "serviceAccountsEnabled": True,
    }


def create_client(token):
    _, _, location = admin("POST", "/clients", token, body=desired_client_payload())
    client_uuid = location.rstrip("/").rsplit("/", 1)[-1]
    print(f"Created client {CLIENT_ID!r} ({client_uuid})")
    return client_uuid


def update_client_attributes(token, client_uuid, existing):
    desired = desired_client_payload()
    merged = {**existing, **desired, "id": client_uuid}
    admin("PUT", f"/clients/{client_uuid}", token, body=merged)
    print(f"Updated mutable attributes of client {CLIENT_ID!r}")


def get_client_secret(token, client_uuid):
    _, body, _ = admin("GET", f"/clients/{client_uuid}/client-secret", token)
    return body["value"]


def get_rotated_client_secret(token, client_uuid):
    """The previous secret, still valid during Keycloak's rotation grace period (client secret
    rotation, supported and enabled by default since Keycloak 26.8.0) - None once that period has
    passed or nothing has ever been rotated."""
    try:
        _, body, _ = admin("GET", f"/clients/{client_uuid}/client-secret/rotated", token)
        return body["value"] if body else None
    except RuntimeError as e:
        if "HTTP 404" in str(e):
            return None
        raise


def rotate_client_secret(token, client_uuid):
    """Keycloak's native rotation: the current secret becomes the rotated (secondary) one,
    still valid during the grace period, and a brand new one becomes current (primary) -
    callers of the old secret keep working until the grace period expires, instead of breaking
    immediately. Returns (primary, secondary-or-None)."""
    admin("POST", f"/clients/{client_uuid}/client-secret", token)
    print(f"Rotated secret for client {CLIENT_ID!r}")
    primary = get_client_secret(token, client_uuid)
    secondary = get_rotated_client_secret(token, client_uuid)
    return primary, secondary


def ensure_audience_mapper(token, client_uuid):
    """Create or correct the hardcoded-audience mapper. Not secret-bearing, so always safe to
    reconcile -- it is what a Forgejo Authorized Integration's exact-match `aud` lookup needs."""
    if not AUDIENCE_CLAIM_VALUE:
        print("AUDIENCE_CLAIM_VALUE not set; skipping audience mapper (create the Forgejo "
              "Authorized Integration first to get its generated audience value)")
        return

    _, mappers, _ = admin("GET", f"/clients/{client_uuid}/protocol-mappers/models", token)
    existing = next((m for m in mappers if m["name"] == AUDIENCE_MAPPER_NAME), None)

    config = {
        "included.client.audience": "",
        "included.custom.audience": AUDIENCE_CLAIM_VALUE,
        "access.token.claim": "true",
        "id.token.claim": "false",
        "introspection.token.claim": "true",
    }
    payload = {
        "name": AUDIENCE_MAPPER_NAME,
        "protocol": "openid-connect",
        "protocolMapper": "oidc-audience-mapper",
        "config": config,
    }

    if existing is None:
        admin("POST", f"/clients/{client_uuid}/protocol-mappers/models", token, body=payload)
        print(f"Created audience mapper on client {CLIENT_ID!r} -> aud={AUDIENCE_CLAIM_VALUE!r}")
    elif existing["config"].get("included.custom.audience") != AUDIENCE_CLAIM_VALUE:
        payload["id"] = existing["id"]
        admin("PUT", f"/clients/{client_uuid}/protocol-mappers/models/{existing['id']}", token, body=payload)
        print(f"Updated audience mapper on client {CLIENT_ID!r} -> aud={AUDIENCE_CLAIM_VALUE!r}")
    else:
        print("Audience mapper already correct")


def k8s_request(method, path, body=None):
    token = open("/var/run/secrets/kubernetes.io/serviceaccount/token").read().strip()
    ctx = ssl.create_default_context(cafile="/var/run/secrets/kubernetes.io/serviceaccount/ca.crt")
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Authorization": f"Bearer {token}"}
    if body is not None:
        headers["Content-Type"] = "application/merge-patch+json" if method == "PATCH" else "application/json"
    req = urllib.request.Request(
        f"https://kubernetes.default.svc{path}", data=data, headers=headers, method=method,
    )
    try:
        with urllib.request.urlopen(req, context=ctx) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return 404, None
        raise RuntimeError(f"{method} {path} -> HTTP {e.code}: {e.read().decode(errors='replace')}") from None


def store_secret_in_k8s(primary_secret, secondary_secret=None):
    """secondary_secret (Keycloak's "rotated" secret) is included only while it exists, so a
    consumer - e.g. GitHub Actions - can keep using either during the grace period and only
    needs `client-secret` the rest of the time."""
    import base64

    def b64(s):
        return base64.b64encode(s.encode()).decode()

    path = f"/api/v1/namespaces/{K8S_NAMESPACE}/secrets/{K8S_SECRET_NAME}"
    data = {
        "client-id": b64(CLIENT_ID),
        "client-secret": b64(primary_secret),
        "keycloak-url": b64(KEYCLOAK_URL),
        "realm": b64(REALM),
    }
    status, _ = k8s_request("GET", path)
    if status == 404:
        if secondary_secret:
            data["client-secret-previous"] = b64(secondary_secret)
        k8s_request("POST", f"/api/v1/namespaces/{K8S_NAMESPACE}/secrets", body={
            "apiVersion": "v1",
            "kind": "Secret",
            "metadata": {"name": K8S_SECRET_NAME, "namespace": K8S_NAMESPACE},
            "type": "Opaque",
            "data": data,
        })
        print(f"Created Secret {K8S_NAMESPACE}/{K8S_SECRET_NAME}")
    else:
        # JSON merge-patch: a null value removes the key, so an expired/absent secondary is
        # dropped from the Secret instead of lingering there looking valid once Keycloak's own
        # grace period has actually passed.
        data["client-secret-previous"] = b64(secondary_secret) if secondary_secret else None
        k8s_request("PATCH", path, body={"data": data})
        print(f"Updated Secret {K8S_NAMESPACE}/{K8S_SECRET_NAME}")


def main():
    token = get_admin_token()
    existing = find_client(token)

    if existing is None:
        client_uuid = create_client(token)
        ensure_audience_mapper(token, client_uuid)
        secret = get_client_secret(token, client_uuid)
        store_secret_in_k8s(secret)
        print("Done: client created.")
        return

    client_uuid = existing["id"]
    desired = desired_client_payload()
    attrs_drifted = any(existing.get(k) != v for k, v in desired.items() if k != "clientId")

    if not FORCE and not ROTATE:
        if attrs_drifted:
            print(f"DRIFT DETECTED on existing client {CLIENT_ID!r}: attributes differ from "
                  "desired state. No changes applied -- set force=true to apply them.")
        if AUDIENCE_CLAIM_VALUE:
            _, mappers, _ = admin("GET", f"/clients/{client_uuid}/protocol-mappers/models", token)
            mapper = next((m for m in mappers if m["name"] == AUDIENCE_MAPPER_NAME), None)
            if mapper is None or mapper["config"].get("included.custom.audience") != AUDIENCE_CLAIM_VALUE:
                print("DRIFT DETECTED: audience mapper missing or incorrect. "
                      "No changes applied -- set force=true to apply it.")
        print(f"Client {CLIENT_ID!r} already exists; leaving it and its secret untouched.")
        return

    if FORCE:
        if attrs_drifted:
            update_client_attributes(token, client_uuid, existing)
        ensure_audience_mapper(token, client_uuid)

    if ROTATE:
        primary, secondary = rotate_client_secret(token, client_uuid)
        store_secret_in_k8s(primary, secondary)

    print("Done: existing client reconciled.")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # noqa: BLE001 - top-level job entrypoint, surface any failure clearly
        print(f"FAILED: {e}", file=sys.stderr)
        sys.exit(1)
