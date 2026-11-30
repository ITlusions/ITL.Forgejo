"""
Known Keycloak Operator gap (see docs/2-chart-resources/2.3-oidc-login.md): the Operator
accepts "DEVICE" in a KeycloakOIDCClient's spec.client.loginFlows and reports a clean
reconcile, but never actually sets the `oauth2.device.authorization.grant.enabled` client
attribute Keycloak itself needs for the device-code flow to work - confirmed live, same
failure as the `forgejo` client originally hit (currently fixed there only as a manual,
untracked PUT - see 7.1.1.3-platform-admin-guide.md). This script automates that same PUT for
TARGET_CLIENT_ID, run idempotently every helm upgrade, so this gap doesn't need a second manual
fix per new DEVICE-flow client.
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


def main():
    token = get_admin_token()
    _, clients = admin("GET", f"/clients?clientId={TARGET_CLIENT_ID}", token)
    if not clients:
        print(f"FAILED: client {TARGET_CLIENT_ID!r} does not exist in realm {REALM!r}", file=sys.stderr)
        sys.exit(1)
    client = clients[0]
    attributes = client.get("attributes") or {}
    if attributes.get("oauth2.device.authorization.grant.enabled") == "true":
        print(f"{TARGET_CLIENT_ID!r} already has device-authorization-grant enabled")
        return
    attributes["oauth2.device.authorization.grant.enabled"] = "true"
    client["attributes"] = attributes
    admin("PUT", f"/clients/{client['id']}", token, body=client)
    print(f"Enabled device-authorization-grant on {TARGET_CLIENT_ID!r}")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"FAILED: {e}", file=sys.stderr)
        sys.exit(1)
