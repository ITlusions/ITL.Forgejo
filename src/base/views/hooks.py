"""POST /github-webhook: GitHub's `repository` events, authenticated by HMAC signature."""

import hashlib
import hmac
import json

from flask import Response, request

from base.config.settings import ALLOWED_ORGS, SKIP_ARCHIVED, SKIP_FORKS
from base.portal import respond
from base.services import credentials, github, metrics


def github_webhook() -> Response:
    if not credentials.github_app_configured():
        return respond(503, "GitHub App not configured yet - visit /setup first")

    raw_body = request.get_data()

    webhook_secret = (credentials.read_credential("webhook_secret") or "").strip().encode()
    signature = request.headers.get("X-Hub-Signature-256", "")
    expected = "sha256=" + hmac.new(webhook_secret, raw_body, hashlib.sha256).hexdigest()
    # Compared as bytes so a non-ASCII header value is a plain mismatch instead of a TypeError.
    if not hmac.compare_digest(signature.encode(), expected.encode()):
        return respond(401, "invalid signature")

    event = request.headers.get("X-GitHub-Event", "")
    if event != "repository":
        return respond(200, f"ignored: event={event!r}, only 'repository' is handled")

    try:
        payload = json.loads(raw_body)
    except json.JSONDecodeError:
        return respond(400, "invalid JSON body")

    action = payload.get("action")
    if action != "created":
        return respond(200, f"ignored: action={action!r}, only 'created' is handled")

    repo = payload.get("repository", {})
    owner_login = repo.get("owner", {}).get("login", "")
    if owner_login not in ALLOWED_ORGS:
        return respond(200, f"ignored: owner {owner_login!r} not in ALLOWED_ORGS {sorted(ALLOWED_ORGS)}")
    if SKIP_FORKS and repo.get("fork"):
        return respond(200, "ignored: fork")
    if SKIP_ARCHIVED and repo.get("archived"):
        return respond(200, "ignored: archived")

    try:
        created, message = github.provision_repo(owner_login, repo.get("name", ""))
        metrics.count_event("webhook_integration_created" if created else "webhook_integration_exists")
        return respond(201 if created else 200, message)
    except Exception as e:  # noqa: BLE001 - must always answer GitHub, never hang/crash
        metrics.count_event("webhook_failed")
        return respond(500, f"failed: {e}")
