"""Setup wizard for the GitHub App: explain, create via manifest flow, or import credentials.

/setup, /setup/import and /manage/app/remove are behind the manager gate; the GitHub redirect
back to /github-app-callback is not (GitHub's browser redirect carries only the one-time code).

The wizard pages render inside the full portal shell when the request carries an identity (every manager page does);
the callback may arrive without one and then falls back to the minimal shell.
"""

import html
import json
import os
import urllib.error

from flask import Response, render_template, request

from base.config.settings import (
    CREDENTIALS_SECRET_NAME,
    ICON_URL,
    MANIFEST_NAME,
    OWNER_ORG,
)
from base.layout import _app_page, _install_checklist_html, _page
from base.portal import current_identity, read_form, require_manager, respond, show
from base.services import audit, credentials, github

# Where an operator drops the App's private key on the pod (kubectl cp). Reading it from there keeps the key out of
# the browser and the proxy logs; pasting it into the form stays available as a marked fallback.
APP_KEY_FILE = os.environ.get("APP_PRIVATE_KEY_FILE", "/tmp/itl-github-app.pem")
KEY_FILE_MAX_BYTES = 16 * 1024
STEPS = ("Learn", "Create", "Install")


def _raw_query_params() -> dict:
    """Split the raw query string by hand without percent-decoding, as the first version did; keep that
    (a manifest `code` is plain hex, and `step` is a fixed word)."""
    query = request.query_string.decode()
    return dict(p.split("=", 1) for p in query.split("&") if "=" in p)


def _html(title: str, body: str) -> Response:
    identity = current_identity()
    if identity:
        return respond(200, _app_page(title, "", identity, body, areas=("public",)), content_type="text/html")
    return respond(200, _page(title, body), content_type="text/html")


def read_key_file() -> str | None:
    """The private key from the drop file, or None when there is no usable file there. Never raises and never
    returns or logs anything but a PEM-looking text: a stray file must not end up in the Secret."""
    try:
        if os.path.getsize(APP_KEY_FILE) > KEY_FILE_MAX_BYTES:
            return None
        with open(APP_KEY_FILE, encoding="utf-8") as f:
            text = f.read().strip()
    except (OSError, UnicodeDecodeError):
        return None
    return text if text.startswith("-----BEGIN") and "PRIVATE KEY-----" in text else None


def _setup_page() -> Response:
    step = _raw_query_params().get("step", "")

    if credentials.github_app_configured():
        app_id = (credentials.read_credential("app_id") or "?").strip()
        body = render_template(
            "setup_configured.html", steps=STEPS, app_id=app_id,
            secret_name=CREDENTIALS_SECRET_NAME, checklist=_install_checklist_html(),
        )
        return _html("GitHub App already configured", body)

    if step != "create":
        # Step 1 always comes first: explain what the wizard does before showing any button.
        body = render_template(
            "setup_learn.html", steps=STEPS, owner_org=OWNER_ORG,
            permissions=list(github.github_app_manifest()["default_permissions"].items()),
        )
        return _html(f"Set up {MANIFEST_NAME}", body)

    body = render_template(
        "setup_create.html", steps=STEPS, owner_org=OWNER_ORG, manifest_name=MANIFEST_NAME,
        icon_url=ICON_URL, manifest_attr=html.escape(json.dumps(github.github_app_manifest()), quote=True),
        key_file=APP_KEY_FILE, key_file_found=read_key_file() is not None,
    )
    return _html(f"Create the {MANIFEST_NAME} GitHub App", body)


def setup() -> Response:
    who = require_manager()
    if isinstance(who, Response):
        return who
    return _setup_page()


def setup_import() -> Response:
    identity = require_manager()
    if isinstance(identity, Response):
        return identity
    if credentials.github_app_configured():
        return _setup_page()
    params = read_form()
    # The key comes from the pod file unless one was pasted (the marked fallback in the form).
    pasted = params.get("pem", "").strip()
    key_file_text = None if pasted else read_key_file()
    values = {k: params.get(k, "").strip() for k in ("app_id", "client_id", "client_secret", "webhook_secret", "slug")}
    values["pem"] = pasted or key_file_text or ""
    missing = [k for k in ("app_id", "client_id", "client_secret", "webhook_secret", "slug", "pem") if not values[k]]
    if missing:
        return respond(400, f"missing required field(s): {', '.join(missing)}")
    github.store_app_credentials(values)
    source = " (key from pod file)" if key_file_text else ""
    audit.append_audit(identity, "Imported App credentials", f"{values['slug']} ({values['app_id']}){source}")
    removed_key_file = False
    if key_file_text:
        # The key now lives in the Secret; do not leave a second copy on the pod's disk.
        try:
            os.remove(APP_KEY_FILE)
            removed_key_file = True
        except OSError:
            pass
    body = render_template(
        "setup_imported.html", steps=STEPS, from_file=bool(key_file_text), removed_key_file=removed_key_file,
        key_file=APP_KEY_FILE, checklist=_install_checklist_html(known_slug=values["slug"]),
    )
    return _html("GitHub App credentials imported", body)


def callback() -> Response:
    code = _raw_query_params().get("code")
    if not code:
        return respond(400, "missing ?code= - this endpoint is only meant to be hit by "
                            "GitHub's own redirect after /setup")
    try:
        conversion = github.exchange_manifest_code(code)
        github.store_app_credentials({
            "app_id": conversion["id"],
            "client_id": conversion["client_id"],
            "client_secret": conversion["client_secret"],
            "webhook_secret": conversion["webhook_secret"],
            "pem": conversion["pem"],
            "slug": conversion["slug"],
        })
        app_id = conversion["id"]
        audit.append_audit(current_identity() or "setup wizard", "Created GitHub App",
                           f"{conversion['slug']} ({app_id})")
        body = render_template(
            "setup_created.html", steps=STEPS, app_name=conversion.get("name", MANIFEST_NAME),
            app_id=app_id, checklist=_install_checklist_html(known_slug=conversion["slug"]),
        )
        return _html("GitHub App created", body)
    except urllib.error.HTTPError as e:
        return respond(502, f"GitHub rejected the code exchange: HTTP {e.code} {e.read().decode(errors='replace')}")
    except Exception as e:  # noqa: BLE001 - must always answer, never hang/crash
        return respond(500, f"failed: {e}")


def app_remove() -> Response:
    """Only forgets the credentials Secret so /setup can create a fresh App. CIIntegration CRs and
    the App on GitHub's side are deliberately left alone."""
    identity = require_manager()
    if isinstance(identity, Response):
        return identity
    audit.append_audit(identity, "Removed App configuration", CREDENTIALS_SECRET_NAME)
    try:
        deleted = github.delete_app_credentials()
    except Exception as e:  # noqa: BLE001 - show the failure on the page instead of a bare 500
        return show("overview", flash=f"could not remove the App's stored credentials: {e}")
    if not deleted:
        return show("overview", flash="there were no stored App credentials to remove. "
                                      "CIIntegration CRs were not touched.")
    return show("overview", flash="removed the App's stored credentials - /setup can configure a new App now. "
                                  "CIIntegration CRs were not touched.")
