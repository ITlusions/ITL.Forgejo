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
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request


KEYCLOAK_URL = os.environ["KEYCLOAK_URL"]
KEYCLOAK_REALM = os.environ["KEYCLOAK_REALM"]
CLIENT_ID = os.environ["CLIENT_ID"]
KEYCLOAK_SCOPE = os.environ["KEYCLOAK_SCOPE"]
# Space-separated extra scope(s) to request alongside KEYCLOAK_SCOPE - e.g. the audit-only
# package-type claim (see values.yaml's packageTypeAuditLabel). Optional: "" if none configured.
EXTRA_KEYCLOAK_SCOPES = os.environ.get("EXTRA_KEYCLOAK_SCOPES", "").strip()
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
            return resp.status, resp.read(), dict(resp.headers)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), dict(exc.headers)


def verify_registry_token(registry, token):
    """The real docker-registry-v2 auth flow, not a single Basic-auth probe: a bare /v2/
    ping returning 401 is EXPECTED (that's the challenge, not a failure) - confirmed live that
    treating any 401 as "probably fine" let a token Forgejo's own /v2/token endpoint explicitly
    rejects ({"errors":[{"code":"UNAUTHORIZED"}]}) through silently. The only way to know the
    credential actually works is to follow the challenge to its token endpoint and then use
    the real scoped bearer token it returns against a real registry read."""
    ping_status, _, ping_headers = http("GET", f"https://{registry}/v2/")
    challenge = ping_headers.get("Www-Authenticate", ping_headers.get("WWW-Authenticate", ""))
    realm_match = re.search(r'realm="([^"]+)"', challenge)
    service_match = re.search(r'service="([^"]+)"', challenge)
    if not realm_match:
        return ping_status == 200, f"no WWW-Authenticate challenge on /v2/ (HTTP {ping_status})"

    realm = realm_match.group(1)
    service = service_match.group(1) if service_match else ""
    auth_header = "Basic " + base64.b64encode(f"x:{token}".encode()).decode()
    token_url = f"{realm}?service={urllib.parse.quote(service)}&scope={urllib.parse.quote('registry:catalog:*')}"
    token_status, token_body, _ = http("GET", token_url, headers={"Authorization": auth_header})
    if token_status != 200:
        return False, f"token exchange at {realm} failed (HTTP {token_status}): {token_body.decode(errors='replace')}"

    bearer = json.loads(token_body).get("token")
    if not bearer:
        return False, f"token exchange at {realm} returned no 'token' field: {token_body.decode(errors='replace')}"

    catalog_status, catalog_body, _ = http(
        "GET", f"https://{registry}/v2/_catalog", headers={"Authorization": f"Bearer {bearer}"}
    )
    if catalog_status != 200:
        return False, f"/v2/_catalog with the exchanged bearer token returned HTTP {catalog_status}: {catalog_body.decode(errors='replace')}"
    return True, f"/v2/_catalog returned HTTP 200 with a real exchanged bearer token"


client_secret = read_secret_key(CLIENT_SECRET_NAME, CLIENT_SECRET_NAMESPACE, "client-secret")

status, body, _ = http(
    "POST",
    f"{KEYCLOAK_URL}/realms/{KEYCLOAK_REALM}/protocol/openid-connect/token",
    headers={"Content-Type": "application/x-www-form-urlencoded"},
    form_body={
        "grant_type": "client_credentials",
        "client_id": CLIENT_ID,
        "client_secret": client_secret,
        # KEYCLOAK_SCOPE is attached as an OPTIONAL client-scope (set_packages_read_scope.py),
        # not a default one - Keycloak only includes its claim/audience mapper in the token if
        # explicitly requested here. Confirmed live: omitting this produced a token Forgejo's
        # own /v2/token endpoint rejected outright ({"errors":[{"code":"UNAUTHORIZED"}]}), not
        # a vague/ambiguous failure - the token was simply missing what the Authorized
        # Integration matches on. EXTRA_KEYCLOAK_SCOPES (e.g. the audit-only package-type
        # claim) rides along in the same space-separated scope parameter - it does NOT change
        # what this token can access, only what shows up in it for later audit.
        "scope": f"{KEYCLOAK_SCOPE} {EXTRA_KEYCLOAK_SCOPES}".strip(),
    },
)
if status != 200:
    print(f"Keycloak token request failed (HTTP {status}): {body.decode(errors='replace')}", file=sys.stderr)
    sys.exit(1)

access_token = json.loads(body)["access_token"]
print("fetched a fresh Keycloak access token")

# Self-verify against the actual registry before writing anything - a token that can't
# authenticate is worse than no Secret at all (fails loudly here instead of silently later as
# an opaque ImagePullBackOff). Follows the real docker-registry-v2 challenge/exchange flow, not
# a single Basic-auth probe - see verify_registry_token's own docstring for why that matters.
ok, detail = verify_registry_token(REGISTRY, access_token)
if not ok:
    print(f"registry self-check failed: {detail}", file=sys.stderr)
    sys.exit(1)
print(f"registry self-check passed: {detail}")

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
