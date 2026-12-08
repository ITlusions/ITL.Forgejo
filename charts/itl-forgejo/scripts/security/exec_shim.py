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

# Fixed allowlist of issuers this shim will ever create an Authorized Integration for - the
# Keycloak realm (client-secret/signed-jwt strategies) plus the two known external-OIDC issuers
# (github-oidc/forgejo-oidc, see reconcile_ci_integrations.py's GithubOidcStrategy/
# ForgejoOidcStrategy and docs/1-ci-integrations/1.9-signed-jwt-auth.md). Not a free-form field:
# a caller of this endpoint can only ever point Forgejo's trust at one of these three issuers,
# never an arbitrary attacker-supplied one, even if the caller itself is compromised.
KEYCLOAK_ISSUER = f"{os.environ['KEYCLOAK_URL'].rstrip('/')}/realms/{os.environ['KEYCLOAK_REALM']}"
GITHUB_OIDC_ISSUER = "https://token.actions.githubusercontent.com"
FORGEJO_OIDC_ISSUER = "urn:forgejo:authorized-integrations:actions"
ALLOWED_ISSUERS = {KEYCLOAK_ISSUER, GITHUB_OIDC_ISSUER, FORGEJO_OIDC_ISSUER}

# Claim shapes this shim will build, keyed by which issuer they're valid for. Each entry is
# (cli_flag, claim_key, value_pattern) - the claim's VALUE (the part after "=") must match
# value_pattern, so a caller can only ever assert "this specific, well-shaped repo/client
# identity", never an arbitrary string, wildcard-everything glob, or a second claim bolted onto
# the first via embedded shell/CLI metacharacters.
_ORG_REPO = r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+"
# GitHub: one repo (--claim-eq) or an explicit list of repos (--claim-in, what the reconciler sends for
# a CIIntegration with spec.repoNames). The list is org/repo items only, comma separated, at most 50:
# no wildcards, no empty items, no whitespace, so it can never widen to "every repo".
_MAX_REPO_LIST = 50
CLAIM_SHAPES = {
    KEYCLOAK_ISSUER: [("--claim-eq", "azp", r"[A-Za-z0-9_.-]+")],
    GITHUB_OIDC_ISSUER: [
        ("--claim-eq", "repository", _ORG_REPO),
        ("--claim-in", "repository", rf"{_ORG_REPO}(,{_ORG_REPO}){{0,{_MAX_REPO_LIST - 1}}}"),
    ],
    FORGEJO_OIDC_ISSUER: [("--claim-glob", "sub", rf"repo:{_ORG_REPO}:\*")],
}


# external-oidc (GitLab preset). SECURITY-RELEVANT: this widens what the shim will create, so it is
# as narrow as the reconciler's OIDC_PRESETS output and nothing more. External issuers come ONLY
# from this allow-list (chart value ciIntegrationController.externalOidc.allowedIssuers); empty
# means none are accepted, exactly as before this feature existed. Keep the claim names in sync
# with OIDC_PRESETS in reconcile_ci_integrations.py.
EXTERNAL_OIDC_ALLOWED_ISSUERS = os.environ.get("EXTERNAL_OIDC_ALLOWED_ISSUERS", "")
_REF_GLOB = r"[A-Za-z0-9._/*-]{1,128}"
EXTERNAL_PROJECT_CLAIM = "project_path"
EXTERNAL_CLAIM_SHAPES = [
    ("--claim-eq", EXTERNAL_PROJECT_CLAIM, r"[A-Za-z0-9._-]{1,128}(/[A-Za-z0-9._-]{1,128}){1,9}"),
    ("--claim-eq", "ref_protected", r"true"),
    ("--claim-glob", "ref", _REF_GLOB),
    ("--claim-glob-in", "ref", rf"{_REF_GLOB}(,{_REF_GLOB}){{1,9}}"),
]
EXTERNAL_MAX_RULES = 3  # project + protected ref + one ref rule


def _normalize_external_issuer(issuer):
    return issuer.removesuffix("/")


def _external_issuers():
    return {_normalize_external_issuer(i.strip()) for i in EXTERNAL_OIDC_ALLOWED_ISSUERS.split(",") if i.strip()}


def _resolve_external_issuer(issuer):
    """The normalized issuer if it is exactly on the external allow-list (and is not one of the
    fixed issuers above, which keep their own rules), else None."""
    if issuer in ALLOWED_ISSUERS:
        return None
    normalized = _normalize_external_issuer(issuer)
    return normalized if normalized in _external_issuers() and normalized not in ALLOWED_ISSUERS else None


def _validate_external_rule_set(rules):
    """rules: list of (flag, claim) already shape-checked. Each (flag, key) at most once, a ref
    claim at most once overall, the project claim REQUIRED so a binding can never be issuer-wide."""
    if len(rules) > EXTERNAL_MAX_RULES:
        raise ValueError(f"too many claim rules for an external issuer (max {EXTERNAL_MAX_RULES})")
    keys = [claim.partition("=")[0] for _, claim in rules]
    if len(set(keys)) != len(keys):
        raise ValueError("duplicate claim name in claim_rules for an external issuer")
    if not any(f == "--claim-eq" and k == EXTERNAL_PROJECT_CLAIM for (f, _), k in zip(rules, keys)):
        raise ValueError(f"an external issuer requires a --claim-eq {EXTERNAL_PROJECT_CLAIM}=<group/project> rule")


def _validate_claim(issuer, flag, claim, external=False):
    shapes = CLAIM_SHAPES.get(issuer)
    if shapes is None and external:
        shapes = EXTERNAL_CLAIM_SHAPES
    if shapes is None:
        raise ValueError(f"issuer not in the fixed claim-shape allowlist: {issuer!r}")
    key, _, value = claim.partition("=")
    for allowed_flag, allowed_key, value_pattern in shapes:
        if flag == allowed_flag and key == allowed_key and re.fullmatch(value_pattern, value):
            return
    raise ValueError(f"claim {claim!r} with flag {flag!r} does not match the allowed shape for issuer {issuer!r}")


def forgejo_exec(*args):
    result = subprocess.run(
        ["kubectl", "exec", "-n", FORGEJO_NAMESPACE, f"deploy/{FORGEJO_RELEASE_NAME}", "--", *args],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"forgejo {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout


def handle_create_authorized_integration(body):
    for field in ("username", "name", "issuer", "scope"):
        if not isinstance(body.get(field), str) or not body[field]:
            raise ValueError(f"missing or invalid field: {field}")
    issuer = body["issuer"]
    external_issuer = _resolve_external_issuer(issuer)
    if external_issuer is not None:
        issuer = external_issuer  # forwarded normalized, same as the reconciler sends it
    elif issuer not in ALLOWED_ISSUERS:
        raise ValueError(f"issuer not in the fixed allowlist: {issuer!r}")
    external = external_issuer is not None

    # Two claim shapes, kept backward-compatible: the original single `claim_eq` string (the
    # only shape the Keycloak-backed strategies ever needed, still exactly what they send), or
    # the newer `claim_rules` list of {flag, claim} for the external-OIDC strategies, which also
    # carry which repo they're scoped to. Exactly one of the two must be given - never both, and
    # never neither.
    claim_eq = body.get("claim_eq")
    claim_rules = body.get("claim_rules")
    if (claim_eq is None) == (claim_rules is None):
        raise ValueError("exactly one of claim_eq or claim_rules must be given")

    args = ["forgejo", "admin", "user", "create-authorized-integration",
            "--username", body["username"], "--name", body["name"], "--issuer", issuer,
            "--scope", body["scope"]]

    if claim_eq is not None:
        if external:
            # The legacy single claim could carry ref_protected alone, i.e. an issuer-wide binding.
            raise ValueError("an external issuer must use claim_rules, not claim_eq")
        if not isinstance(claim_eq, str) or not claim_eq:
            raise ValueError("invalid field: claim_eq")
        _validate_claim(issuer, "--claim-eq", claim_eq)
        args.extend(["--claim-eq", claim_eq])
    else:
        if not isinstance(claim_rules, list) or not claim_rules:
            raise ValueError("invalid field: claim_rules (must be a non-empty list)")
        allowed_flags = (
            ("--claim-eq", "--claim-glob", "--claim-glob-in") if external else ("--claim-eq", "--claim-glob", "--claim-in")
        )
        checked = []
        for rule in claim_rules:
            if not isinstance(rule, dict):
                raise ValueError("invalid claim_rules entry: must be an object")
            flag, claim = rule.get("flag"), rule.get("claim")
            if flag not in allowed_flags or not isinstance(claim, str) or not claim:
                raise ValueError(f"invalid claim_rules entry: {rule!r}")
            _validate_claim(issuer, flag, claim, external)
            checked.append((flag, claim))
        if external:
            _validate_external_rule_set(checked)
        for flag, claim in checked:
            args.extend([flag, claim])
        # Deliberately no --repo here: it restricts a repo-scoped *permission* (e.g.
        # write:repository), and Forgejo's own CLI rejects combining it with write:package
        # (confirmed live - "invalid scope: cannot be combined with scope write:package") since
        # packages aren't a per-repo concept in Forgejo at all. The actual "only this repo's CI
        # can authenticate" restriction is already the claim rule above, matched against the
        # external token's own claims - --repo would be redundant for that, not an extra layer.

    output = forgejo_exec(*args)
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
