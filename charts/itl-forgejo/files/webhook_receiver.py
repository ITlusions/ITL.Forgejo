"""GitHub -> Forgejo CIIntegration auto-provisioning webhook receiver.

Feature-flagged by githubWebhookAutomation.enabled (values.yaml) - see
docs/1-ci-integrations/1.9-github-webhook-automation.md for the full picture. This process is
the *receiving* half: GitHub POSTs a "repository" event here on repo creation (in the
configured repoOrg), and - if the repo name matches repoNamePattern and no CIIntegration with
the derived name already exists - this applies a new CIIntegration CR for it, same shape as
docs/1-ci-integrations/1.4-onboarding-crd.md's Option B, with no human having to write one by
hand. The scheduled reconciler (reconcile_ci_integrations.py) picks it up from there exactly
like any other CR - this script's only job is "decide a new CR is needed, and apply it".

Stdlib only (http.server, hmac, hashlib, json, subprocess) - same "no custom image" style as
the rest of this chart's CronJobs, just running as a long-lived Deployment instead of a Job
since it has to be reachable for GitHub to POST to at any time.
"""
import hashlib
import hmac
import json
import logging
import os
import re
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("webhook-receiver")

WEBHOOK_SECRET = os.environ["WEBHOOK_SECRET"]
REPO_ORG = os.environ["REPO_ORG"]
REPO_NAME_PATTERN = re.compile(os.environ.get("REPO_NAME_PATTERN", ".*"))
FORGEJO_ORG = os.environ["FORGEJO_ORG"]
TEAM_NAME = os.environ.get("TEAM_NAME", "ci-publishers")
DEFAULT_SCOPE = os.environ.get("DEFAULT_SCOPE", "read:package")
CR_NAMESPACE = os.environ["CR_NAMESPACE"]
PORT = int(os.environ.get("PORT", "8080"))

# Kept intentionally small: this receiver only ever creates a brand-new CR for a brand-new
# repo. It never edits or deletes an existing one - no auto-provisioned integration can
# clobber a hand-written entry from values.yaml or a manually-applied CR (see
# ensure_not_already_present below, which checks by name before doing anything).


def derive_client_id(repo_name: str) -> str:
    # spotinfo-cli -> spotinfo-cli-ci - same convention as every hand-written entry in
    # values.yaml's ciIntegrationInstances list, so an auto-provisioned integration is
    # indistinguishable from a hand-added one once it exists.
    return f"{repo_name}-ci"


def ciintegration_exists(name: str) -> bool:
    result = subprocess.run(
        ["kubectl", "get", "ciintegration", name, "-n", CR_NAMESPACE],
        capture_output=True, text=True,
    )
    return result.returncode == 0


def apply_ciintegration(repo_name: str) -> str:
    client_id = derive_client_id(repo_name)
    manifest = {
        "apiVersion": "ci.itl.io/v1alpha1",
        "kind": "CIIntegration",
        "metadata": {"name": client_id, "namespace": CR_NAMESPACE},
        "spec": {
            "clientId": client_id,
            "forgejoUsername": f"{client_id}-bot",
            "org": FORGEJO_ORG,
            "teamName": TEAM_NAME,
            "scope": DEFAULT_SCOPE,
            "repoProvider": "github",
            "repoOrg": REPO_ORG,
            "repoName": repo_name,
            "configureGithub": False,
            "authStrategy": "github-oidc",
        },
    }
    result = subprocess.run(
        ["kubectl", "apply", "-n", CR_NAMESPACE, "-f", "-"],
        input=json.dumps(manifest), capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"kubectl apply failed for {client_id}: {result.stderr.strip()}")
    log.info("applied CIIntegration %s for repo %s: %s", client_id, repo_name, result.stdout.strip())
    return client_id


def verify_signature(body: bytes, signature_header: str) -> bool:
    if not signature_header or not signature_header.startswith("sha256="):
        return False
    expected = hmac.new(WEBHOOK_SECRET.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(f"sha256={expected}", signature_header)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        log.info("%s - %s", self.client_address[0], fmt % args)

    def _respond(self, code: int, body: str):
        self.send_response(code)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(body.encode())

    def do_GET(self):
        if self.path == "/healthz":
            self._respond(200, "ok")
        else:
            self._respond(404, "not found")

    def do_POST(self):
        if self.path != "/webhook":
            self._respond(404, "not found")
            return

        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)

        if not verify_signature(body, self.headers.get("X-Hub-Signature-256", "")):
            log.warning("rejected webhook: signature mismatch")
            self._respond(401, "signature mismatch")
            return

        event = self.headers.get("X-GitHub-Event", "")
        if event == "ping":
            self._respond(200, "pong")
            return
        if event != "repository":
            self._respond(200, f"ignored event: {event}")
            return

        try:
            payload = json.loads(body)
        except json.JSONDecodeError:
            self._respond(400, "invalid JSON")
            return

        if payload.get("action") != "created":
            self._respond(200, "ignored action")
            return

        repo = payload.get("repository", {})
        repo_name = repo.get("name", "")
        repo_org = repo.get("owner", {}).get("login", "")

        if repo_org != REPO_ORG:
            self._respond(200, f"ignored org: {repo_org}")
            return
        if not REPO_NAME_PATTERN.fullmatch(repo_name):
            self._respond(200, f"ignored repo name: {repo_name}")
            return

        client_id = derive_client_id(repo_name)
        if ciintegration_exists(client_id):
            log.info("CIIntegration %s already exists, skipping", client_id)
            self._respond(200, f"already exists: {client_id}")
            return

        try:
            apply_ciintegration(repo_name)
        except RuntimeError as exc:
            log.error(str(exc))
            self._respond(500, str(exc))
            return

        self._respond(201, f"created: {client_id}")


def main():
    log.info("listening on :%d (repoOrg=%s, forgejoOrg=%s, pattern=%s)",
              PORT, REPO_ORG, FORGEJO_ORG, REPO_NAME_PATTERN.pattern)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()


if __name__ == "__main__":
    sys.exit(main())
