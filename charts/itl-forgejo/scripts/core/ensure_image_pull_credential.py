"""Ensure a static, kubernetes.io/dockerconfigjson imagePullSecret exists and is fresh in every
target namespace, backed by a plain Forgejo access token minted (via admin sudo) for a bot
account. Runs on a schedule, not just once - see the CronJob's own comment for why.

Idempotent on the TARGET SECRET's age, not on the Forgejo token: Forgejo only returns a
personal access token's raw value once, at creation, so there is nothing to compare on a
retry. The Secret carries two annotations that make rotation possible without ever re-reading
the token value back out: `forgejo-token-name` (so a later run can revoke it) and
`forgejo-token-minted-at` (a Unix timestamp, so a later run knows whether it's still fresh).

A namespace already holding a Secret younger than MAX_AGE_DAYS is left untouched. A new token
is minted - once, shared across every namespace due for rotation in this run - only if at
least one needs it, and every DISTINCT previous token name found across those namespaces is
revoked only after the new token is verified and written everywhere it's needed - never before,
so there is no window with zero valid credential.
"""

import base64
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request


def read_secret_file(path):
    with open(path) as f:
        return f.read().strip()


FORGEJO_BASE = os.environ["FORGEJO_BASE"]
BOT_USERNAME = os.environ["BOT_USERNAME"]
TOKEN_NAME_PREFIX = os.environ["TOKEN_NAME_PREFIX"]
SECRET_NAME = os.environ["SECRET_NAME"]
REGISTRY = os.environ["REGISTRY"]
TARGET_NAMESPACES = [ns for ns in os.environ["TARGET_NAMESPACES"].split(",") if ns]
MAX_AGE_SECONDS = int(os.environ["MAX_AGE_DAYS"]) * 86400

ADMIN_USER = read_secret_file("/var/run/secrets/admin/username")
ADMIN_PASS = read_secret_file("/var/run/secrets/admin/password")

ANNOTATION_TOKEN_NAME = "itlusions.com/forgejo-token-name"
ANNOTATION_MINTED_AT = "itlusions.com/forgejo-token-minted-at"


def basic_auth_header(user, password):
    raw = f"{user}:{password}".encode()
    return "Basic " + base64.b64encode(raw).decode()


def http(method, url, auth=None, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    if auth:
        req.add_header("Authorization", basic_auth_header(*auth))
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status, resp.read(), dict(resp.headers)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), dict(exc.headers)


def verify_registry_token(registry, token):
    """The real docker-registry-v2 auth flow, not a single Basic-auth probe: a bare /v2/ ping
    returning 401 is EXPECTED (that's the challenge, not a failure). The only way to know the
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
    return True, "/v2/_catalog returned HTTP 200 with a real exchanged bearer token"


def kubectl(*args, check=True, input_text=None):
    result = subprocess.run(
        ["kubectl", *args], capture_output=True, text=True, input=input_text
    )
    if check and result.returncode != 0:
        print(f"kubectl {' '.join(args)} failed: {result.stderr}", file=sys.stderr)
        sys.exit(1)
    return result


def get_secret_annotations(namespace):
    """Returns (exists, token_name_or_None, minted_at_or_None)."""
    result = kubectl(
        "get", "secret", SECRET_NAME, "-n", namespace,
        "-o", "jsonpath={.metadata.annotations}", check=False,
    )
    if result.returncode != 0:
        return False, None, None
    try:
        annotations = json.loads(result.stdout) if result.stdout.strip() else {}
    except json.JSONDecodeError:
        annotations = {}
    return True, annotations.get(ANNOTATION_TOKEN_NAME), annotations.get(ANNOTATION_MINTED_AT)


def needs_rotation(exists, minted_at):
    if not exists:
        return True
    if minted_at is None:
        # Pre-dates this annotation (e.g. the original one-shot Job's Secret) - rotate once to
        # start tracking age properly, rather than assuming it's either fresh or stale.
        return True
    try:
        age = time.time() - float(minted_at)
    except ValueError:
        return True
    return age > MAX_AGE_SECONDS


print(f"waiting for forgejo API at {FORGEJO_BASE}...")
for _ in range(30):
    status, _, _ = http("GET", f"{FORGEJO_BASE}/api/v1/user", auth=(ADMIN_USER, ADMIN_PASS))
    if status == 200:
        break
    time.sleep(5)
else:
    print("forgejo API never became reachable", file=sys.stderr)
    sys.exit(1)

current = {ns: get_secret_annotations(ns) for ns in TARGET_NAMESPACES}
due = [ns for ns, (exists, _, minted_at) in current.items() if needs_rotation(exists, minted_at)]

if not due:
    print(f"{SECRET_NAME} is still fresh (< {MAX_AGE_SECONDS // 86400}d old) in every target namespace - nothing to do")
    sys.exit(0)

print(f"{SECRET_NAME} needs (re)minting in {due}")

token_name = f"{TOKEN_NAME_PREFIX}-{int(time.time())}"
status, body, _ = http(
    "POST",
    f"{FORGEJO_BASE}/api/v1/users/{BOT_USERNAME}/tokens?sudo={BOT_USERNAME}",
    auth=(ADMIN_USER, ADMIN_PASS),
    body={"name": token_name, "scopes": ["read:package"]},
)
if status != 201:
    print(f"token creation failed (HTTP {status}): {body.decode(errors='replace')}", file=sys.stderr)
    sys.exit(1)

token = json.loads(body)["sha1"]
minted_at = str(int(time.time()))
print(f"minted token '{token_name}' for {BOT_USERNAME}")

# Self-verify against the actual registry before writing anything - a token that can't
# authenticate is worse than no Secret at all (fails loudly here instead of silently later as
# an opaque ImagePullBackOff). Follows the real docker-registry-v2 challenge/exchange flow, not
# a single Basic-auth probe - see verify_registry_token's own docstring for why that matters
# (confirmed live against the oidc strategy's own token: a bare 401 on /v2/ is NOT, by itself,
# proof a credential works).
ok, detail = verify_registry_token(REGISTRY, token)
if not ok:
    print(f"registry self-check failed: {detail}", file=sys.stderr)
    sys.exit(1)
print(f"registry self-check passed: {detail}")

auth_b64 = base64.b64encode(f"x:{token}".encode()).decode()
dockerconfigjson = json.dumps({"auths": {REGISTRY: {"username": "x", "password": token, "auth": auth_b64}}})

old_token_names = set()
for ns in due:
    exists, old_token_name, _ = current[ns]
    if old_token_name:
        old_token_names.add(old_token_name)

    print(f"writing {SECRET_NAME} into {ns}...")
    manifest = kubectl(
        "create", "secret", "generic", SECRET_NAME,
        "-n", ns,
        f"--from-literal=.dockerconfigjson={dockerconfigjson}",
        "--type=kubernetes.io/dockerconfigjson",
        "--dry-run=client", "-o", "json",
    ).stdout
    secret_obj = json.loads(manifest)
    secret_obj.setdefault("metadata", {}).setdefault("annotations", {}).update({
        ANNOTATION_TOKEN_NAME: token_name,
        ANNOTATION_MINTED_AT: minted_at,
    })
    kubectl("apply", "-n", ns, "-f", "-", input_text=json.dumps(secret_obj))

# Only now that the new token is live everywhere it's needed - revoke whatever it replaced.
# Never revoke before the new one is written: that would leave a real window with no valid
# credential if anything above failed partway through.
for old_name in old_token_names:
    print(f"revoking superseded token '{old_name}'...")
    status, body, _ = http(
        "DELETE",
        f"{FORGEJO_BASE}/api/v1/users/{BOT_USERNAME}/tokens/{old_name}?sudo={BOT_USERNAME}",
        auth=(ADMIN_USER, ADMIN_PASS),
    )
    if status != 204:
        # Non-fatal: the new token already works, and an un-revoked old token is a cleanup
        # issue, not a security gap worse than what this run already fixed.
        print(f"  warning: revoke failed (HTTP {status}): {body.decode(errors='replace')}", file=sys.stderr)

print("done")
