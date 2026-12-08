"""One-shot, idempotent installer for the GitHub org webhook that feeds webhook_receiver.py.

Runs as a Helm hook Job (post-install,post-upgrade) when githubWebhookAutomation.enabled is
true - see docs/1-ci-integrations/1.9-github-webhook-automation.md. Creates (or updates, if one
already exists for this receiver's URL) a "repository"-events webhook on the GitHub org named
by REPO_ORG, pointing at this release's own Ingress host.

Two auth modes for calling GitHub's API, selected by AUTH_MODE:

  classic-pat   Reuses the same long-lived PAT already required for ciIntegrationDefaults.
                githubTokenSecretName (configureGithub's secret-writing automation, see
                1.6-github-automation.md) - the mode the user asked for by default: "we moeten
                gebruik maken van dezelfde github token". Needs `admin:org_hook` (classic) or
                org-level "Webhooks: write" (fine-grained) in addition to whatever
                configureGithub already needed.

  github-app    No long-lived PAT at all - authenticates as a GitHub App instead (JWT signed
                with the App's private key, RS256) and exchanges that for a short-lived
                (~1h) installation access token, used only for this one API call. This is the
                answer to "secretless": GitHub has no way to make a *server-to-server* call
                with literally zero stored credential (something has to prove the caller's
                identity), but a GitHub App's private key is the closest practical equivalent -
                scoped to exactly the permissions the App was granted, rotatable independently
                of any human's PAT, and never used to mint a token that outlives this one
                script run. A plain OAuth App (the kind backing "Sign in with GitHub") doesn't
                fit here: it authenticates a *user* via a browser redirect, with no flow for an
                unattended background job to act as itself.
"""
import base64
import json
import os
import subprocess
import time
import urllib.error
import urllib.request

AUTH_MODE = os.environ["AUTH_MODE"]
REPO_ORG = os.environ["REPO_ORG"]
WEBHOOK_URL = os.environ["WEBHOOK_URL"]
WEBHOOK_SECRET = os.environ["WEBHOOK_SECRET"]


def get_token_classic_pat() -> str:
    token_path = "/var/run/secrets/github-token/token"
    with open(token_path, encoding="utf-8") as fh:
        return fh.read().strip()


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _sign_jwt_rs256(app_id: str, private_key_pem: str) -> str:
    # Minimal RS256 JWT signing without pyjwt/cryptography as a hard dependency - this is the
    # one place in the chart that needs an asymmetric signature, so it's done with the
    # `openssl` CLI (already present in python:3.12-slim's base image via libssl, but the
    # binary itself comes from installing openssl at container start - see the Job template)
    # rather than pulling in a Python crypto stack for a single call.
    now = int(time.time())
    header = {"alg": "RS256", "typ": "JWT"}
    payload = {"iat": now - 60, "exp": now + 540, "iss": app_id}
    signing_input = f"{_b64url(json.dumps(header).encode())}.{_b64url(json.dumps(payload).encode())}"

    key_path = "/tmp/github-app-private-key.pem"
    with open(key_path, "w", encoding="utf-8") as fh:
        fh.write(private_key_pem)

    result = subprocess.run(
        ["openssl", "dgst", "-sha256", "-sign", key_path],
        input=signing_input.encode(), capture_output=True, check=True,
    )
    return f"{signing_input}.{_b64url(result.stdout)}"


def get_token_github_app() -> str:
    app_id = os.environ["GITHUB_APP_ID"]
    installation_id = os.environ["GITHUB_APP_INSTALLATION_ID"]
    with open("/var/run/secrets/github-app/private-key.pem", encoding="utf-8") as fh:
        private_key_pem = fh.read()

    jwt_token = _sign_jwt_rs256(app_id, private_key_pem)

    req = urllib.request.Request(
        f"https://api.github.com/app/installations/{installation_id}/access_tokens",
        method="POST",
        headers={
            "Authorization": f"Bearer {jwt_token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2026-11-28",
        },
    )
    with urllib.request.urlopen(req) as resp:
        return json.loads(resp.read())["token"]


def gh_api(token: str, method: str, path: str, body: dict | None = None):
    req = urllib.request.Request(
        f"https://api.github.com{path}",
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2026-11-28",
        },
    )
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


def main():
    token = get_token_classic_pat() if AUTH_MODE == "classic-pat" else get_token_github_app()

    status, hooks = gh_api(token, "GET", f"/orgs/{REPO_ORG}/hooks")
    if status != 200:
        raise SystemExit(f"listing org hooks failed ({status}): {hooks}")

    existing = next((h for h in hooks if h.get("config", {}).get("url") == WEBHOOK_URL), None)

    hook_config = {
        "name": "web",
        "active": True,
        "events": ["repository"],
        "config": {
            "url": WEBHOOK_URL,
            "content_type": "json",
            "secret": WEBHOOK_SECRET,
            "insecure_ssl": "0",
        },
    }

    if existing is None:
        status, result = gh_api(token, "POST", f"/orgs/{REPO_ORG}/hooks", hook_config)
        action = "created"
    else:
        # PATCH re-sends the secret too - rotating it here is as simple as re-running this Job
        # (every `helm upgrade` when the flag stays enabled, matching ensure_github_secrets'
        # own "re-running is a no-op or a refresh, never wasteful" idempotency rule).
        status, result = gh_api(
            token, "PATCH", f"/orgs/{REPO_ORG}/hooks/{existing['id']}",
            {"active": True, "events": hook_config["events"], "config": hook_config["config"]},
        )
        action = "updated"

    if status not in (200, 201):
        raise SystemExit(f"{action} hook failed ({status}): {result}")

    print(f"{action} org webhook {result.get('id')} on {REPO_ORG} -> {WEBHOOK_URL}")


if __name__ == "__main__":
    main()
