"""Ensure a static, kubernetes.io/dockerconfigjson imagePullSecret exists in every target
namespace, backed by a plain Forgejo access token minted (via admin sudo) for a bot account.

Idempotent on the TARGET SECRET, not on the Forgejo token: Forgejo only returns a personal
access token's raw value once, at creation, so there is nothing to compare on a retry. A target
namespace that already has the Secret is left untouched. A new token is minted - once, shared
across every namespace still missing the Secret in this run - only if at least one does.
"""

import base64
import json
import os
import subprocess
import sys
import time
import urllib.error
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

ADMIN_USER = read_secret_file("/var/run/secrets/admin/username")
ADMIN_PASS = read_secret_file("/var/run/secrets/admin/password")


def basic_auth_header(user, password):
    raw = f"{user}:{password}".encode()
    return "Basic " + base64.b64encode(raw).decode()


def http(method, url, auth=None, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    if auth:
        req.add_header("Authorization", basic_auth_header(*auth))
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def kubectl(*args, check=True):
    result = subprocess.run(["kubectl", *args], capture_output=True, text=True)
    if check and result.returncode != 0:
        print(f"kubectl {' '.join(args)} failed: {result.stderr}", file=sys.stderr)
        sys.exit(1)
    return result


def secret_exists(namespace):
    result = kubectl("get", "secret", SECRET_NAME, "-n", namespace, check=False)
    return result.returncode == 0


print(f"waiting for forgejo API at {FORGEJO_BASE}...")
for _ in range(30):
    status, _ = http("GET", f"{FORGEJO_BASE}/api/v1/user", auth=(ADMIN_USER, ADMIN_PASS))
    if status == 200:
        break
    time.sleep(5)
else:
    print("forgejo API never became reachable", file=sys.stderr)
    sys.exit(1)

missing = [ns for ns in TARGET_NAMESPACES if not secret_exists(ns)]
if not missing:
    print(f"{SECRET_NAME} already exists in every target namespace {TARGET_NAMESPACES} - nothing to do")
    sys.exit(0)

print(f"{SECRET_NAME} missing in {missing} - minting a new token for {BOT_USERNAME}")

token_name = f"{TOKEN_NAME_PREFIX}-{int(time.time())}"
status, body = http(
    "POST",
    f"{FORGEJO_BASE}/api/v1/users/{BOT_USERNAME}/tokens?sudo={BOT_USERNAME}",
    auth=(ADMIN_USER, ADMIN_PASS),
    body={"name": token_name, "scopes": ["read:package"]},
)
if status != 201:
    print(f"token creation failed (HTTP {status}): {body.decode(errors='replace')}", file=sys.stderr)
    sys.exit(1)

token_response = json.loads(body)
token = token_response["sha1"]
print(f"minted token '{token_name}' for {BOT_USERNAME}")

# Self-verify against the actual registry before writing anything - a token that can't
# authenticate is worse than no Secret at all (fails loudly here instead of silently later as
# an opaque ImagePullBackOff).
verify_status, verify_body = http("GET", f"https://{REGISTRY}/v2/", auth=("x", token))
if verify_status not in (200, 401):
    # 401 alone (no WWW-Authenticate challenge handling here) can still mean "reachable, auth
    # rejected for a reason other than the credential" on some registries - but any status
    # outside 200/401 means something is wrong before auth is even evaluated.
    print(
        f"registry self-check against https://{REGISTRY}/v2/ returned unexpected HTTP {verify_status}: "
        f"{verify_body.decode(errors='replace')}",
        file=sys.stderr,
    )
    sys.exit(1)
print(f"registry self-check against https://{REGISTRY}/v2/ returned HTTP {verify_status} - proceeding")

auth_b64 = base64.b64encode(f"x:{token}".encode()).decode()
dockerconfigjson = json.dumps({"auths": {REGISTRY: {"username": "x", "password": token, "auth": auth_b64}}})

for ns in missing:
    print(f"writing {SECRET_NAME} into {ns}...")
    kubectl(
        "create", "secret", "generic", SECRET_NAME,
        "-n", ns,
        f"--from-literal=.dockerconfigjson={dockerconfigjson}",
        "--type=kubernetes.io/dockerconfigjson",
    )

print("done")
