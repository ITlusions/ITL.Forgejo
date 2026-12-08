"""Reconciles every OrgRbac custom resource in CR_NAMESPACE.

Same CRD-driven-on-a-schedule pattern as reconcile_ci_integrations.py, for standard
admins/contributors/viewers RBAC per Forgejo organization instead of per-repo CI publish
credentials - see orgrbac-crd.yaml's own comment for what this automates.

Two profiles, controlled by spec.profile (default "simple"): "simple" only reconciles tiers
(blanket org-wide teams); "advanced" also reconciles scopedTeams (per-repo teams,
includes_all_repositories: false) for access that needs to differ from the org's blanket
tiers. Advanced is additive - an org's tiers are always reconciled regardless of profile.

Per-org steps (ensure_keycloak_group, ensure_forgejo_team) are independent and safe to retry.
The group-team-map step is not: Forgejo has exactly one OAuth2 source for every org, so every
CR's tiers are collected first and the merged map is applied once at the end, after every CR's
independent steps succeeded - a single CR's failure must not push a partial/wrong map live.
"""

import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.request
from datetime import datetime, timezone


def read_secret_file(path, default=None):
    # Secret values are mounted files, not env vars - see reconcile_ci_integrations.py's
    # identical helper/comment for why (incidental-leak vectors, not a privilege boundary).
    try:
        with open(path) as f:
            return f.read().strip()
    except FileNotFoundError:
        if default is not None:
            return default
        raise


CR_NAMESPACE = os.environ["CR_NAMESPACE"]
FORGEJO_NAMESPACE = os.environ["FORGEJO_NAMESPACE"]
FORGEJO_RELEASE_NAME = os.environ["FORGEJO_RELEASE_NAME"]
KEYCLOAK_NAMESPACE = os.environ["KEYCLOAK_NAMESPACE"]
KEYCLOAK_REALM = os.environ["KEYCLOAK_REALM"]
KEYCLOAK_URL = os.environ["KEYCLOAK_URL"].rstrip("/")
FORGEJO_ADMIN_USER = read_secret_file("/var/run/secrets/creds/username")
FORGEJO_ADMIN_PASS = read_secret_file("/var/run/secrets/creds/password")
ADMIN_SECRET_NAME = os.environ["ADMIN_SECRET_NAME"]
OIDC_CLIENT_ID = os.environ.get("OIDC_CLIENT_ID", "forgejo")
OAUTH_SOURCE_NAME = os.environ.get("OAUTH_SOURCE_NAME", "keycloak")
# Only read if some CR actually has spec.configureGithub: true - same opt-in secret as
# reconcile_ci_integrations.py's GITHUB_TOKEN_SECRET_NAME, same reasoning: never required just
# to reconcile CRs that don't ask for it (e.g. SPOTinfo, where this reconciler's own GitHub
# token has no admin rights on that org).
GITHUB_TOKEN_SECRET_NAME = os.environ.get("GITHUB_TOKEN_SECRET_NAME", "")
# "exec" (default) calls `forgejo admin ...` directly via kubectl exec. "shim" instead POSTs to
# the exec-shim Service (scripts/security/exec_shim.py / templates/security/shim-proxy.yaml) - see
# reconcile_ci_integrations.py's identical comment and execHardening in values.yaml.
EXEC_STRATEGY = os.environ.get("EXEC_STRATEGY", "exec")
EXEC_SHIM_URL = os.environ.get("EXEC_SHIM_URL", "")
EXEC_SHIM_TOKEN = read_secret_file("/var/run/secrets/exec-shim/token", default="")

FORGEJO_BASE = f"http://{FORGEJO_RELEASE_NAME}-http.{FORGEJO_NAMESPACE}.svc.cluster.local:3000"
GROUPS_CLAIM_NAME = "groups"
GROUPS_MAPPER_NAME = "groups"


def kubectl(*args, input=None):
    result = subprocess.run(["kubectl", *args], input=input, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"kubectl {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout


def forgejo_exec(*args):
    return kubectl("exec", "-n", FORGEJO_NAMESPACE, f"deploy/{FORGEJO_RELEASE_NAME}", "--", *args)


def exec_shim_call(path, body):
    import urllib.error
    import urllib.request

    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {EXEC_SHIM_TOKEN}"}
    req = urllib.request.Request(
        f"{EXEC_SHIM_URL}{path}", data=json.dumps(body).encode(), headers=headers, method="POST"
    )
    try:
        with urllib.request.urlopen(req) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"exec-shim {path} -> HTTP {e.code}: {e.read().decode(errors='replace')}") from None


def http(method, url, token=None, body=None, form=False, auth=None):
    import urllib.error
    import urllib.request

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
    if auth:
        import base64
        req.add_header("Authorization", "Basic " + base64.b64encode(f"{auth[0]}:{auth[1]}".encode()).decode())
    try:
        with urllib.request.urlopen(req) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"{method} {url} -> HTTP {e.code}: {e.read().decode(errors='replace')}") from None


def read_secret_key(name, namespace, key):
    import base64
    encoded = kubectl("get", "secret", name, "-n", namespace, "-o", f"jsonpath={{.data.{key}}}")
    return base64.b64decode(encoded).decode()


def get_keycloak_admin_token():
    client_id = read_secret_key(ADMIN_SECRET_NAME, KEYCLOAK_NAMESPACE, "client-id")
    client_secret = read_secret_key(ADMIN_SECRET_NAME, KEYCLOAK_NAMESPACE, "client-secret")
    _, body = http(
        "POST", f"{KEYCLOAK_URL}/realms/master/protocol/openid-connect/token",
        body={"grant_type": "client_credentials", "client_id": client_id, "client_secret": client_secret},
        form=True,
    )
    return body["access_token"]


def keycloak_admin(method, path, token, body=None):
    return http(method, f"{KEYCLOAK_URL}/admin/realms/{KEYCLOAK_REALM}{path}", token=token, body=body)


def ensure_keycloak_group(name, token):
    _, groups = keycloak_admin("GET", "/groups", token)
    existing = next((g for g in groups or [] if g["name"] == name), None)
    if existing is not None:
        return existing["id"], f"group {name} already exists"
    _, created = keycloak_admin("POST", "/groups", token, body={"name": name})
    # Keycloak's POST /groups returns 201 with no body (just a Location header) on some
    # versions - re-GET by name rather than trust a returned id that may not be there.
    _, groups = keycloak_admin("GET", "/groups", token)
    group_id = next(g["id"] for g in groups if g["name"] == name)
    return group_id, f"created group {name}"


def find_keycloak_user(identifier, token):
    # Accepts either a Keycloak username (e.g. "nwa0x54", often opaque for a federated/SSO
    # account) or an email address - whichever a human actually has memorized, since members:
    # is meant to be filled in by hand.
    param = "email" if "@" in identifier else "username"
    _, users = keycloak_admin("GET", f"/users?{param}={identifier}&exact=true", token)
    return users[0] if users else None


def ensure_group_members(group_id, group_name, usernames, token):
    # members: is the full source of truth for this group once set, not an allow-list to add
    # to - a user removed from it here is removed from the live Keycloak group too, so losing
    # access to a tier is as simple as deleting their line. But the field is optional, and
    # omitting it entirely (None, not []) must leave membership alone - otherwise a tier that
    # never declared members: would have anyone added by hand in the Keycloak console wiped
    # out on the next reconcile, which is not what "optional" should mean.
    if usernames is None:
        return None

    desired = {}
    for username in usernames:
        user = find_keycloak_user(username, token)
        if not user:
            raise RuntimeError(f"Keycloak user {username!r} not found (listed as a member of {group_name!r})")
        desired[user["id"]] = username

    _, current_members = keycloak_admin("GET", f"/groups/{group_id}/members?max=1000", token)
    current_ids = {m["id"] for m in current_members or []}

    added = []
    for user_id, username in desired.items():
        if user_id not in current_ids:
            keycloak_admin("PUT", f"/users/{user_id}/groups/{group_id}", token)
            added.append(username)

    removed = []
    for member in current_members or []:
        if member["id"] not in desired:
            keycloak_admin("DELETE", f"/users/{member['id']}/groups/{group_id}", token)
            removed.append(member.get("username", member["id"]))

    if not added and not removed:
        return f"members of {group_name} already up to date"
    parts = []
    if added:
        parts.append(f"added {', '.join(added)}")
    if removed:
        parts.append(f"removed {', '.join(removed)}")
    return f"{' | '.join(parts)} ({group_name})"


def ensure_groups_claim_mapper(token):
    _, clients = keycloak_admin("GET", f"/clients?clientId={OIDC_CLIENT_ID}", token)
    if not clients:
        raise RuntimeError(f"Keycloak client {OIDC_CLIENT_ID!r} not found in realm {KEYCLOAK_REALM!r}")
    client_uuid = clients[0]["id"]
    _, mappers = keycloak_admin("GET", f"/clients/{client_uuid}/protocol-mappers/models", token)
    if any(m["name"] == GROUPS_MAPPER_NAME for m in mappers or []):
        return f"'{GROUPS_CLAIM_NAME}' claim mapper already on client {OIDC_CLIENT_ID}"
    keycloak_admin(
        "POST", f"/clients/{client_uuid}/protocol-mappers/models", token,
        body={
            "name": GROUPS_MAPPER_NAME,
            "protocol": "openid-connect",
            "protocolMapper": "oidc-group-membership-mapper",
            "config": {
                "full.path": "false",
                "id.token.claim": "true",
                "access.token.claim": "true",
                "userinfo.token.claim": "true",
                "claim.name": GROUPS_CLAIM_NAME,
            },
        },
    )
    return f"added '{GROUPS_CLAIM_NAME}' claim mapper to client {OIDC_CLIENT_ID}"


def ensure_forgejo_org(org):
    # Subsumes seed-organizations-job.yaml's job for any org managed through this CRD - a
    # brand new OrgRbac CR naming an org that doesn't exist yet creates it, same idempotent
    # GET-then-POST-on-404 shape that job already used, instead of requiring that separate
    # Helm-hook-driven `organizations:` list entry first.
    try:
        http("GET", f"{FORGEJO_BASE}/api/v1/orgs/{org}", auth=(FORGEJO_ADMIN_USER, FORGEJO_ADMIN_PASS))
        return f"org {org} already exists"
    except RuntimeError as e:
        if "HTTP 404" not in str(e):
            raise
    http(
        "POST", f"{FORGEJO_BASE}/api/v1/orgs",
        auth=(FORGEJO_ADMIN_USER, FORGEJO_ADMIN_PASS),
        body={"username": org, "full_name": org, "visibility": "private"},
    )
    return f"created org {org}"


def ensure_forgejo_team(org, team, permission):
    _, teams = http("GET", f"{FORGEJO_BASE}/api/v1/orgs/{org}/teams?limit=50",
                     auth=(FORGEJO_ADMIN_USER, FORGEJO_ADMIN_PASS))
    existing = next((t for t in teams or [] if t["name"] == team), None)
    if existing is not None:
        if existing["permission"] == permission:
            return f"team {org}/{team} already exists ({permission})"
        http("PATCH", f"{FORGEJO_BASE}/api/v1/teams/{existing['id']}",
             auth=(FORGEJO_ADMIN_USER, FORGEJO_ADMIN_PASS), body={"permission": permission})
        return f"updated team {org}/{team} -> {permission}"

    units = ["repo.code", "repo.issues", "repo.pulls", "repo.releases", "repo.wiki",
             "repo.projects", "repo.packages", "repo.actions", "repo.ext_issues", "repo.ext_wiki"]
    http(
        "POST", f"{FORGEJO_BASE}/api/v1/orgs/{org}/teams",
        auth=(FORGEJO_ADMIN_USER, FORGEJO_ADMIN_PASS),
        body={
            "name": team, "permission": permission, "includes_all_repositories": True,
            "can_create_org_repo": False, "units": units,
        },
    )
    return f"created team {org}/{team} ({permission})"


def ensure_forgejo_scoped_team(org, team, permission, repos):
    # Same idempotent create/update as ensure_forgejo_team, but includes_all_repositories:
    # false plus an explicit repo list instead of blanket org-wide access - for profile:
    # advanced's per-repo scoped teams. repos: is the full source of truth for this team's
    # repo list, same as tiers[].members is for group membership: a repo removed from it is
    # removed from the live team too.
    units = ["repo.code", "repo.issues", "repo.pulls", "repo.releases", "repo.wiki",
             "repo.projects", "repo.packages", "repo.actions", "repo.ext_issues", "repo.ext_wiki"]
    _, teams = http("GET", f"{FORGEJO_BASE}/api/v1/orgs/{org}/teams?limit=50",
                     auth=(FORGEJO_ADMIN_USER, FORGEJO_ADMIN_PASS))
    existing = next((t for t in teams or [] if t["name"] == team), None)
    if existing is None:
        _, created = http(
            "POST", f"{FORGEJO_BASE}/api/v1/orgs/{org}/teams",
            auth=(FORGEJO_ADMIN_USER, FORGEJO_ADMIN_PASS),
            body={
                "name": team, "permission": permission, "includes_all_repositories": False,
                "can_create_org_repo": False, "units": units,
            },
        )
        team_id = created["id"]
        step = f"created scoped team {org}/{team} ({permission})"
        current_repos = set()
    else:
        team_id = existing["id"]
        if existing["permission"] != permission:
            http("PATCH", f"{FORGEJO_BASE}/api/v1/teams/{team_id}",
                 auth=(FORGEJO_ADMIN_USER, FORGEJO_ADMIN_PASS), body={"permission": permission})
        step = f"scoped team {org}/{team} exists ({permission})"
        _, team_repos = http("GET", f"{FORGEJO_BASE}/api/v1/teams/{team_id}/repos?limit=50",
                              auth=(FORGEJO_ADMIN_USER, FORGEJO_ADMIN_PASS))
        current_repos = {r["name"] for r in team_repos or []}

    desired_repos = set(repos)
    added = desired_repos - current_repos
    removed = current_repos - desired_repos
    for repo in added:
        http("PUT", f"{FORGEJO_BASE}/api/v1/teams/{team_id}/repos/{org}/{repo}",
             auth=(FORGEJO_ADMIN_USER, FORGEJO_ADMIN_PASS))
    for repo in removed:
        http("DELETE", f"{FORGEJO_BASE}/api/v1/teams/{team_id}/repos/{org}/{repo}",
             auth=(FORGEJO_ADMIN_USER, FORGEJO_ADMIN_PASS))

    if added or removed:
        bits = []
        if added:
            bits.append(f"+{','.join(sorted(added))}")
        if removed:
            bits.append(f"-{','.join(sorted(removed))}")
        step += f", repos {' '.join(bits)}"
    return team_id, step


def resolve_tier(org, tier):
    group = tier.get("keycloakGroup") or f"itl-{org.lower()}-forgejo-{tier['name']}"
    github_team = tier.get("githubTeam") or tier["forgejoTeam"]
    return group, tier["forgejoTeam"], tier["permission"], github_team


# The gh CLI is only needed when a tier maps a GitHub team, so it is downloaded on first use instead
# of by an init container on every run. Same pinned version and checksum as the former gh-bin init
# container (gh_2.63.0_checksums.txt).
GH_VERSION = "2.63.0"
GH_SHA256 = "a3a8df5164693e81acf9000b63a2da1a8aca25e4d2c640c466bcedf22c83d5fb"
GH_DIR = os.environ.get("GH_INSTALL_DIR", "/shared")


def ensure_gh():
    """Make sure `gh` is on PATH, downloading the pinned release once per run if it is not."""
    if shutil.which("gh"):
        return
    url = f"https://github.com/cli/cli/releases/download/v{GH_VERSION}/gh_{GH_VERSION}_linux_amd64.tar.gz"
    data, last_error = None, None
    for _ in range(8):  # the first DNS lookups of a fresh pod sometimes fail
        try:
            with urllib.request.urlopen(url, timeout=60) as response:
                data = response.read()
            break
        except Exception as error:  # noqa: BLE001 - retried, then reported below
            last_error = error
            time.sleep(3)
    if data is None:
        raise RuntimeError(f"could not download gh {GH_VERSION}: {last_error}")
    if hashlib.sha256(data).hexdigest() != GH_SHA256:
        raise RuntimeError(f"gh {GH_VERSION} download does not match the pinned checksum")
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        binary = archive.extractfile(f"gh_{GH_VERSION}_linux_amd64/bin/gh")
        target = os.path.join(GH_DIR, "gh")
        with open(target, "wb") as out:
            out.write(binary.read())
    os.chmod(target, 0o755)
    os.environ["PATH"] = GH_DIR + os.pathsep + os.environ.get("PATH", "")


def ensure_github_team(gh_token, github_org, team):
    ensure_gh()
    env = {**os.environ, "GH_TOKEN": gh_token}
    result = subprocess.run(
        ["gh", "api", f"orgs/{github_org}/teams/{team}"],
        capture_output=True, text=True, env=env,
    )
    if result.returncode == 0:
        return f"GitHub team {github_org}/{team} already exists"

    result = subprocess.run(
        ["gh", "api", f"orgs/{github_org}/teams", "-X", "POST",
         "-f", f"name={team}", "-f", "privacy=closed"],
        capture_output=True, text=True, env=env,
    )
    if result.returncode != 0:
        raise RuntimeError(f"gh api orgs/{github_org}/teams (create {team}) failed: {result.stderr.strip()}")
    return f"created GitHub team {github_org}/{team}"


def reconcile_org(cr, token, gh_token):
    name = cr["metadata"]["name"]
    spec = cr["spec"]
    org = spec["org"]
    profile = spec.get("profile", "simple")
    configure_github = spec.get("configureGithub", False)
    github_org = spec.get("githubOrg") or org
    tiers = spec.get("tiers") or [
        {"name": "admins", "forgejoTeam": "Owners", "permission": "owner"},
        {"name": "contributors", "forgejoTeam": "Contributors", "permission": "write"},
        {"name": "viewers", "forgejoTeam": "Viewers", "permission": "read"},
    ]

    if configure_github and not gh_token:
        raise RuntimeError(
            "spec.configureGithub is true but GITHUB_TOKEN_SECRET_NAME is not set - see "
            "ciIntegrationDefaults.githubTokenSecretName in values.yaml"
        )

    steps = [ensure_forgejo_org(org)]
    org_map = {}
    for tier in tiers:
        group, team, permission, github_team = resolve_tier(org, tier)
        group_id, step = ensure_keycloak_group(group, token)
        steps.append(step)
        steps.append(ensure_forgejo_team(org, team, permission))
        members_step = ensure_group_members(group_id, group, tier.get("members"), token)
        if members_step:
            steps.append(members_step)
        org_map[group] = {org: [team]}
        if configure_github:
            steps.append(ensure_github_team(gh_token, github_org, github_team))

    if profile == "advanced":
        for scoped in spec.get("scopedTeams") or []:
            team = scoped["name"]
            group = scoped.get("keycloakGroup") or f"itl-{org.lower()}-forgejo-{team.lower().replace(' ', '-')}"
            group_id, step = ensure_keycloak_group(group, token)
            steps.append(step)
            _, step = ensure_forgejo_scoped_team(org, team, scoped["permission"], scoped["repos"])
            steps.append(step)
            members_step = ensure_group_members(group_id, group, scoped.get("members"), token)
            if members_step:
                steps.append(members_step)
            org_map[group] = {org: [team]}

    print(f"[{name}] (org {org}, profile {profile}) " + " | ".join(steps))
    patch_status(name, "Ready", "; ".join(steps))
    return org_map


def apply_group_team_map(merged_map):
    if EXEC_STRATEGY == "shim":
        result = exec_shim_call("/auth-update-oauth", {
            "oauth_source_name": OAUTH_SOURCE_NAME,
            "group_claim_name": GROUPS_CLAIM_NAME,
            "group_team_map": merged_map,
            "group_team_map_removal": True,
        })
        source_id = result["source_id"]
        return f"applied merged group-team-map ({len(merged_map)} groups) to auth source {OAUTH_SOURCE_NAME} (id {source_id}) via exec-shim"

    listing = forgejo_exec("forgejo", "admin", "auth", "list")
    source_id = None
    for line in listing.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2 and parts[1] == OAUTH_SOURCE_NAME:
            source_id = parts[0]
            break
    if source_id is None:
        raise RuntimeError(f"no Forgejo auth source named {OAUTH_SOURCE_NAME!r} found: {listing!r}")

    forgejo_exec(
        "forgejo", "admin", "auth", "update-oauth", "--id", source_id,
        "--group-claim-name", GROUPS_CLAIM_NAME,
        "--group-team-map", json.dumps(merged_map),
        "--group-team-map-removal",
    )
    return f"applied merged group-team-map ({len(merged_map)} groups) to auth source {OAUTH_SOURCE_NAME} (id {source_id})"


def patch_status(name, phase, message):
    status = {"phase": phase, "message": message,
              "lastReconcileTime": datetime.now(timezone.utc).isoformat()}
    patch = json.dumps({"status": status})
    kubectl("patch", "orgrbac", name, "-n", CR_NAMESPACE,
            "--type=merge", "--subresource=status", "-p", patch)


def main():
    raw = kubectl("get", "orgrbacs", "-n", CR_NAMESPACE, "-o", "json")
    items = json.loads(raw)["items"]
    if not items:
        print("No OrgRbac resources found, nothing to do")
        return

    token = get_keycloak_admin_token()
    print(ensure_groups_claim_mapper(token))

    gh_token = None
    if any(cr["spec"].get("configureGithub", False) for cr in items):
        if not GITHUB_TOKEN_SECRET_NAME:
            raise RuntimeError(
                "a CR has spec.configureGithub: true but GITHUB_TOKEN_SECRET_NAME is not set "
                "- see ciIntegrationDefaults.githubTokenSecretName in values.yaml"
            )
        gh_token = read_secret_key(GITHUB_TOKEN_SECRET_NAME, FORGEJO_NAMESPACE, "token")

    merged_map = {}
    failures = 0
    for cr in items:
        name = cr["metadata"]["name"]
        try:
            merged_map.update(reconcile_org(cr, token, gh_token))
        except Exception as e:  # noqa: BLE001 - one CR's failure must not stop the rest
            failures += 1
            print(f"[{name}] FAILED: {e}", file=sys.stderr)
            try:
                patch_status(name, "Failed", str(e))
            except Exception as patch_err:  # noqa: BLE001
                print(f"[{name}] also failed to patch status: {patch_err}", file=sys.stderr)

    if merged_map:
        print(apply_group_team_map(merged_map))

    if failures:
        sys.exit(1)


if __name__ == "__main__":
    main()
