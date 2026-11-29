"""Narrow HTTP proxy for the two Forgejo CLI operations that have no REST equivalent.

Exists so the ci-integration-reconciler and org-rbac-reconciler ServiceAccounts never need
`pods/exec` into the Forgejo Deployment themselves - that K8s RBAC primitive is all-or-nothing
per pod (grants arbitrary shell access, not just these two commands), so holding it directly on
both general-purpose reconcilers is a broad, hard-to-audit grant. This shim is the only thing
that still holds it, and its own code is the allowlist: exactly two endpoints, each building one
fixed `forgejo admin ...` command from validated request fields - never passing a client-supplied
string straight into a shell command.

Authenticated by a single shared bearer token (EXEC_SHIM_TOKEN, chart-generated, see
exec-shim.yaml) - this is service-to-service traffic within the forgejo namespace, not exposed
outside the cluster.
"""

import json
import os
import re
import subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

FORGEJO_NAMESPACE = os.environ["FORGEJO_NAMESPACE"]
FORGEJO_RELEASE_NAME = os.environ["FORGEJO_RELEASE_NAME"]
# Mounted file, not an env var - avoids the incidental-leak vectors env vars have (/proc
# visibility, child-process inheritance, environment-dumping crash/error-reporting tools).
# Not a privilege-boundary fix - anyone with pods/exec into this container reads either just
# as easily (see execHardening in values.yaml for the actual exec-privilege work).
with open("/var/run/secrets/exec-shim/token") as _f:
    EXEC_SHIM_TOKEN = _f.read().strip()
PORT = int(os.environ.get("EXEC_SHIM_PORT", "8081"))


def forgejo_exec(*args):
    result = subprocess.run(
        ["kubectl", "exec", "-n", FORGEJO_NAMESPACE, f"deploy/{FORGEJO_RELEASE_NAME}", "--", *args],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"forgejo {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout


def handle_create_authorized_integration(body):
    for field in ("username", "name", "issuer", "claim_eq", "scope"):
        if not isinstance(body.get(field), str) or not body[field]:
            raise ValueError(f"missing or invalid field: {field}")
    output = forgejo_exec(
        "forgejo", "admin", "user", "create-authorized-integration",
        "--username", body["username"],
        "--name", body["name"],
        "--issuer", body["issuer"],
        "--claim-eq", body["claim_eq"],
        "--scope", body["scope"],
    )
    match = re.search(r'"audience":\s*"([^"]+)"', output)
    if not match:
        raise RuntimeError(f"could not parse 'audience' from create-authorized-integration output: {output!r}")
    return {"audience": match.group(1)}


def handle_auth_update_oauth(body):
    source_name = body.get("oauth_source_name")
    group_claim_name = body.get("group_claim_name")
    group_team_map = body.get("group_team_map")
    if not isinstance(source_name, str) or not source_name:
        raise ValueError("missing or invalid field: oauth_source_name")
    if not isinstance(group_claim_name, str) or not group_claim_name:
        raise ValueError("missing or invalid field: group_claim_name")
    if not isinstance(group_team_map, dict):
        raise ValueError("missing or invalid field: group_team_map (must be an object)")

    listing = forgejo_exec("forgejo", "admin", "auth", "list")
    source_id = None
    for line in listing.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2 and parts[1] == source_name:
            source_id = parts[0]
            break
    if source_id is None:
        raise RuntimeError(f"no Forgejo auth source named {source_name!r} found: {listing!r}")

    args = [
        "forgejo", "admin", "auth", "update-oauth", "--id", source_id,
        "--group-claim-name", group_claim_name,
        "--group-team-map", json.dumps(group_team_map),
    ]
    if body.get("group_team_map_removal"):
        args.append("--group-team-map-removal")
    forgejo_exec(*args)
    return {"source_id": source_id}


ROUTES = {
    "/create-authorized-integration": handle_create_authorized_integration,
    "/auth-update-oauth": handle_auth_update_oauth,
}


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body):
        payload = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_POST(self):
        if self.headers.get("Authorization") != f"Bearer {EXEC_SHIM_TOKEN}":
            self._send(401, {"error": "unauthorized"})
            return
        route = ROUTES.get(self.path)
        if route is None:
            self._send(404, {"error": f"no such route: {self.path}"})
            return
        length = int(self.headers.get("Content-Length", "0"))
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
            result = route(body)
            self._send(200, result)
        except (ValueError, RuntimeError) as e:
            self._send(400, {"error": str(e)})
        except Exception as e:  # noqa: BLE001 - must always return a response, never crash the server
            self._send(500, {"error": f"internal error: {e}"})

    def log_message(self, fmt, *args):
        print(f"{self.address_string()} - {fmt % args}")


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
