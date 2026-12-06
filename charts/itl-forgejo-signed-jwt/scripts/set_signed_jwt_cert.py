"""Uploads a CI integration's public certificate into Keycloak's jwt.credential slot (Admin
REST API - the KeycloakOIDCClient CRD's auth.certificate field doesn't actually install it).
See this chart's own README.md and itl-forgejo's docs/1-ci-integrations/1.9-signed-jwt-auth.md.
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
CERT_PEM = os.environ["CERT_PEM"]


def http(method, url, token=None, body=None, form=False, multipart=None):
    data, headers = None, {}
    if multipart is not None:
        boundary = "----itlforgejo-signed-jwt-boundary"
        parts = []
        for name, value in multipart.items():
            disposition = f'form-data; name="{name}"'
            if name == "file":
                disposition += '; filename="cert.pem"'
            parts.append(f"--{boundary}\r\nContent-Disposition: {disposition}\r\n\r\n{value}\r\n")
        parts.append(f"--{boundary}--\r\n")
        data = "".join(parts).encode()
        headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
    elif body is not None:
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


def admin(method, path, token, body=None, multipart=None):
    return http(method, f"{KEYCLOAK_URL}/admin/realms/{REALM}{path}", token=token, body=body, multipart=multipart)


def main():
    token = get_admin_token()

    _, clients = admin("GET", f"/clients?clientId={TARGET_CLIENT_ID}", token)
    if not clients:
        print(f"FAILED: client {TARGET_CLIENT_ID!r} does not exist in realm {REALM!r}", file=sys.stderr)
        sys.exit(1)
    client_uuid = clients[0]["id"]

    _, existing = admin("GET", f"/clients/{client_uuid}/certificates/jwt.credential", token)
    # Keycloak stores `certificate` as one continuous base64 string with no line breaks, while
    # a PEM file wraps its base64 body at 64 chars/line - comparing the two directly without
    # stripping the PEM's headers/newlines always reports a mismatch (confirmed live: this
    # caused a spurious re-upload attempt that Keycloak rejected with a 500), even when the
    # certificate is actually identical.
    normalized_new = "".join(
        line for line in CERT_PEM.splitlines() if "BEGIN CERTIFICATE" not in line and "END CERTIFICATE" not in line
    )
    if existing and existing.get("certificate") == normalized_new:
        print(f"Certificate on {TARGET_CLIENT_ID!r} already matches - nothing to do")
        return

    admin(
        "POST", f"/clients/{client_uuid}/certificates/jwt.credential/upload-certificate", token,
        multipart={"keystoreFormat": "Certificate PEM", "file": CERT_PEM},
    )
    print(f"Installed signed-JWT certificate on {TARGET_CLIENT_ID!r}")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # noqa: BLE001 - top-level job entrypoint, surface any failure clearly
        print(f"FAILED: {e}", file=sys.stderr)
        sys.exit(1)
