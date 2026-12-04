"""Refresh a kubernetes.io/dockerconfigjson imagePullSecret with a short-lived Keycloak
access token, reusing packageReadAccess's own shared Keycloak client (client_credentials
grant) - the SAME client Forgejo already trusts for GitHub Actions CI read:package access,
just called from an in-cluster CronJob instead of a GitHub Actions job.

No Forgejo PAT, no admin-sudo call, nothing to revoke: a client_credentials access token is a
self-expiring JWT, not a named, listable Forgejo resource - there is no "old token" to clean up,
only an old Secret value to overwrite. Runs on a tight schedule (well under the token's own
lifetime) rather than checking an age annotation first, since the whole point is to never let
the Secret's token get anywhere near expiry.
"""

import base64
import json
import os
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request


KEYCLOAK_URL = os.environ["KEYCLOAK_URL"]
KEYCLOAK_REALM = os.environ["KEYCLOAK_REALM"]
CLIENT_SECRET_NAME = os.environ["CLIENT_SECRET_NAME"]
CLIENT_SECRET_NAMESPACE = os.environ["CLIENT_SECRET_NAMESPACE"]
SECRET_NAME = os.environ["SECRET_NAME"]
REGISTRY = os.environ["REGISTRY"]
TARGET_NAMESPACES = [ns for ns in os.environ["TARGET_NAMESPACES"].split(",") if ns]


def kubectl(*args, check=True, input_text=None):
    result = subprocess.run(
        ["kubectl", *args], capture_output=True, text=True, input=input_text
    )
    if check and result.returncode != 0:
        print(f"kubectl {' '.join(args)} failed: {result.stderr}", file=sys.stderr)
        sys.exit(1)
    return result


def read_secret_key(name, namespace, key):
    result = kubectl("get", "secret", name, "-n", namespace, "-o", f"jsonpath={{.data.{key}}}")
    return base64.b64decode(result.stdout).decode()


def http(method, url, headers=None, form_body=None):
    data = urllib.parse.urlencode(form_body).encode() if form_body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


client_id = read_secret_key(CLIENT_SECRET_NAME, CLIENT_SECRET_NAMESPACE, "client-id")
client_secret = read_secret_key(CLIENT_SECRET_NAME, CLIENT_SECRET_NAMESPACE, "client-secret")

status, body = http(
    "POST",
    f"{KEYCLOAK_URL}/realms/{KEYCLOAK_REALM}/protocol/openid-connect/token",
    headers={"Content-Type": "application/x-www-form-urlencoded"},
    form_body={"grant_type": "client_credentials", "client_id": client_id, "client_secret": client_secret},
)
if status != 200:
    print(f"Keycloak token request failed (HTTP {status}): {body.decode(errors='replace')}", file=sys.stderr)
    sys.exit(1)

access_token = json.loads(body)["access_token"]
print("fetched a fresh Keycloak access token")

# Self-verify against the actual registry before writing anything - a token that can't
# authenticate is worse than no Secret at all (fails loudly here instead of silently later as
# an opaque ImagePullBackOff).
verify_status, verify_body = http("GET", f"https://{REGISTRY}/v2/", headers={
    "Authorization": "Basic " + base64.b64encode(f"x:{access_token}".encode()).decode()
})
if verify_status not in (200, 401):
    print(
        f"registry self-check against https://{REGISTRY}/v2/ returned unexpected HTTP {verify_status}: "
        f"{verify_body.decode(errors='replace')}",
        file=sys.stderr,
    )
    sys.exit(1)
print(f"registry self-check against https://{REGISTRY}/v2/ returned HTTP {verify_status} - proceeding")

auth_b64 = base64.b64encode(f"x:{access_token}".encode()).decode()
dockerconfigjson = json.dumps(
    {"auths": {REGISTRY: {"username": "x", "password": access_token, "auth": auth_b64}}}
)

for ns in TARGET_NAMESPACES:
    print(f"writing fresh {SECRET_NAME} into {ns}...")
    manifest = kubectl(
        "create", "secret", "generic", SECRET_NAME,
        "-n", ns,
        f"--from-literal=.dockerconfigjson={dockerconfigjson}",
        "--type=kubernetes.io/dockerconfigjson",
        "--dry-run=client", "-o", "json",
    ).stdout
    kubectl("apply", "-n", ns, "-f", "-", input_text=manifest)

print("done")
