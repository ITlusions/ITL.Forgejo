"""GitHub App access: app JWT, installation tokens, org/team/repo lookups, webhook deliveries, App manifest flow.

the App JWT is signed with PyJWT and Secrets go through the Kubernetes client.
"""

import calendar
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import jwt as pyjwt

from base.config.settings import (
    ALLOWED_ORGS,
    CREDENTIALS_SECRET_NAME,
    DEFAULT_AUTH_STRATEGY,
    HOMEPAGE_URL,
    MANIFEST_NAME,
    PUBLIC_BASE_URL,
    RELEASE_NAMESPACE,
)
from base.services import kube
from base.services.ciintegrations import (
    ciintegration_exists,
    create_ciintegration,
    slugify,
)
from base.services.credentials import github_app_configured, read_credential


def app_jwt() -> str:
    """A short-lived JWT the App signs (RS256) with its own private key, used only to mint
    installation access tokens (never sent to GitHub for anything else)."""
    app_id = (read_credential("app_id") or "").strip()
    pem = read_credential("pem") or ""
    now = int(time.time())
    return pyjwt.encode({"iat": now - 60, "exp": now + 300, "iss": app_id}, pem, algorithm="RS256")

_installation_token_cache = {}  # org -> (token, expires_at_epoch)


def installation_token(org: str) -> str:
    """An installation access token scoped to this App's installation on `org` - lasts ~1h per
    GitHub, cached here (module-level, fine for this single long-running process) with a 60s
    safety margin so a request never straddles expiry mid-call."""
    cached = _installation_token_cache.get(org)
    if cached and cached[1] > time.time() + 60:
        return cached[0]
    jwt = app_jwt()
    req = urllib.request.Request(
        f"https://api.github.com/orgs/{org}/installation",
        headers={"Authorization": f"Bearer {jwt}", "Accept": "application/vnd.github+json"},
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        installation_id = json.loads(resp.read())["id"]
    req = urllib.request.Request(
        f"https://api.github.com/app/installations/{installation_id}/access_tokens",
        method="POST",
        headers={"Authorization": f"Bearer {jwt}", "Accept": "application/vnd.github+json"},
        data=b"",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        data = json.loads(resp.read())
    expires_at = calendar.timegm(time.strptime(data["expires_at"], "%Y-%m-%dT%H:%M:%SZ"))
    _installation_token_cache[org] = (data["token"], expires_at)
    return data["token"]


def list_org_owners(org: str) -> list:
    """GitHub logins with the org's 'admin' (Owner) role - needs the App's `members: read`
    permission. An App already installed before this permission was added to the manifest
    needs that permission change approved by an org admin on GitHub first (the same one-time
    consent GitHub requires for any permission grant) - until then this fails closed (empty
    list, logged, never raised) rather than blocking anything else on this page."""
    try:
        token = installation_token(org)
        req = urllib.request.Request(
            f"https://api.github.com/orgs/{org}/members?role=admin&per_page=100",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            return [m["login"] for m in json.loads(resp.read())]
    except Exception as e:  # noqa: BLE001 - best-effort org-owner lookup, never fatal
        print(f"list_org_owners({org!r}) failed: {e}", flush=True)
        return []


def list_team_members(org: str, team_slug: str) -> list:
    """Same `members: read` permission and same fail-closed behavior as list_org_owners."""
    try:
        token = installation_token(org)
        req = urllib.request.Request(
            f"https://api.github.com/orgs/{org}/teams/{team_slug}/members?per_page=100",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            return [m["login"] for m in json.loads(resp.read())]
    except Exception as e:  # noqa: BLE001 - best-effort team lookup, never fatal
        print(f"list_team_members({org!r}, {team_slug!r}) failed: {e}", flush=True)
        return []


_directory_cache = {"at": 0.0, "data": None}


DIRECTORY_TTL_SECONDS = 300


def _github_paged(token: str, path: str) -> list:
    """Every page of a GitHub list endpoint (100 is the maximum page size)."""
    out, page = [], 1
    while True:
        sep = "&" if "?" in path else "?"
        req = urllib.request.Request(
            f"https://api.github.com{path}{sep}per_page=100&page={page}",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            batch = json.loads(resp.read())
        out.extend(batch)
        if len(batch) < 100:
            return out
        page += 1


def list_org_directory() -> list:
    """Members and teams of every allowed org, for the Add manager autocomplete - same
    `members: read` App permission as list_org_owners(). Cached for a few minutes so typing in
    the dialog doesn't hit GitHub per keystroke. An org whose lookup fails is just left out."""
    if not github_app_configured():
        return []
    if _directory_cache["data"] is not None and time.time() - _directory_cache["at"] < DIRECTORY_TTL_SECONDS:
        return _directory_cache["data"]
    entries = []
    for org in sorted(ALLOWED_ORGS):
        try:
            token = installation_token(org)
            members = _github_paged(token, f"/orgs/{org}/members")
            teams = _github_paged(token, f"/orgs/{org}/teams")
        except Exception as e:  # noqa: BLE001 - autocomplete is a convenience, never fatal
            print(f"list_org_directory({org!r}) failed: {e}", flush=True)
            continue
        entries += [{"kind": "user", "value": m["login"].lower(), "label": m["login"], "sub": org,
                     "avatar": m.get("avatar_url", "")} for m in members]
        entries += [{"kind": "team", "value": f"{org}/{t['slug']}", "label": t.get("name") or t["slug"],
                     "sub": f"{org}/{t['slug']}" + (f" - {t['description']}" if t.get("description") else ""),
                     "avatar": ""} for t in teams]
    _directory_cache.update(at=time.time(), data=entries)
    return entries


def list_installation_repos(org: str) -> list:
    """Repos this App's installation on `org` can actually see, via `GET
    /installation/repositories` scoped to that org's own installation token - needs no
    permission beyond having an installation at all (this just reflects what "All
    repositories" vs. a selected subset already covers), unlike the two lookups above."""
    try:
        token = installation_token(org)
        # 100 is GitHub's maximum page size - keep paging until total_count is reached, or
        # anything past the first 100 repos silently never shows up.
        names, page, total = [], 1, None
        while total is None or len(names) < total:
            req = urllib.request.Request(
                f"https://api.github.com/installation/repositories?per_page=100&page={page}",
                headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read())
            total = data.get("total_count", 0)
            batch = data.get("repositories", [])
            if not batch:
                break
            names.extend(r["name"] for r in batch)
            page += 1
        return sorted(names)
    except Exception as e:  # noqa: BLE001 - best-effort repo lookup, dropdown just falls back
        print(f"list_installation_repos({org!r}) failed: {e}", flush=True)
        return []


def _github_app_request(method: str, path: str, jwt: str | None = None):
    req = urllib.request.Request(
        f"https://api.github.com{path}", method=method, data=b"" if method == "POST" else None,
        headers={"Authorization": f"Bearer {jwt or app_jwt()}", "Accept": "application/vnd.github+json"},
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        body = resp.read()
        return json.loads(body) if body else None


def list_webhook_deliveries(limit: int = 30):
    """GitHub's own record of every webhook it sent this App, enriched with each delivery's
    repo and the receiver's actual response text (from the per-delivery detail call, run in
    parallel). None when the App isn't configured or GitHub can't be reached."""
    if not github_app_configured():
        return None
    try:
        jwt = app_jwt()
        deliveries = _github_app_request("GET", f"/app/hook/deliveries?per_page={limit}", jwt) or []
    except Exception as e:  # noqa: BLE001 - status page, must still render
        print(f"list_webhook_deliveries failed: {e}", flush=True)
        return None

    def enrich(d):
        try:
            detail = _github_app_request("GET", f"/app/hook/deliveries/{d['id']}", jwt) or {}
            payload = (detail.get("request") or {}).get("payload") or {}
            subject = ((payload.get("repository") or {}).get("full_name")
                       or ((payload.get("installation") or {}).get("account") or {}).get("login") or "")
            response = (detail.get("response") or {}).get("payload") or ""
        except Exception:  # noqa: BLE001 - show the delivery without its detail
            subject, response = "", ""
        return {**d, "subject": subject, "response": response if isinstance(response, str) else json.dumps(response)}

    with ThreadPoolExecutor(max_workers=8) as pool:
        return list(pool.map(enrich, deliveries))


def redeliver_webhook(delivery_id: str) -> None:
    _github_app_request("POST", f"/app/hook/deliveries/{int(delivery_id)}/attempts")


def provision_repo(owner_login: str, repo_name: str) -> tuple:
    """The one CR-creation sequence shared by the webhook handler (automatic, on `repository:
    created`) and /manage/reprovision (manual, for a repo that pre-dates the App install or
    whose webhook delivery was missed) - same mechanical clientId/username derivation, same
    idempotent skip-if-exists check, so a repo onboarded either way ends up identical. Returns
    (created: bool, message: str)."""
    slug = slugify(repo_name)
    client_id = f"{slug}-ci"
    username = f"{slug}-ci-bot"
    if ciintegration_exists(client_id):
        return False, f"CIIntegration {client_id!r} already exists, skipping"
    create_ciintegration(client_id, username, owner_login, repo_name)
    return True, (
        f"created CIIntegration {client_id!r} for {owner_login}/{repo_name} "
        f"(authStrategy={DEFAULT_AUTH_STRATEGY!r}) - the crd-path reconciler will provision "
        f"write+read Authorized Integrations on its next scheduled pass"
    )


def github_app_manifest() -> dict:
    return {
        "name": MANIFEST_NAME,
        "url": HOMEPAGE_URL,
        # GitHub renders this as Markdown on the App's own public page
        # (github.com/apps/<slug>) - worth being explicit here since that's the one place an
        # org admin reviewing installs sees *why* this App exists, with no other context.
        "description": (
            "Zero-touch onboarding for **OIDC Trusted Publishing and Consuming** - Zero "
            "Trust, no secrets to manage.\n\n"
            "Watches for new repositories in this org and automatically provisions their CI "
            "access: a workflow exchanges its short-lived GitHub Actions OIDC token for "
            "credentials on the fly, instead of a static npm/PyPI/Docker token sitting in a "
            "repo secret to leak or rotate.\n\n"
            "Permissions are read-only apart from one - `metadata` to receive the `repository` "
            "event, `members` to look up org owners/teams for this receiver's own admin-access "
            "list, `contents` to read package and workflow files for the portal's pages. The one "
            "write permission is `actions_variables`: the cluster's reconciler uses it to keep the "
            "`FORGEJO_OIDC_AUDIENCE` Actions variables on onboarded repositories current. It "
            "cannot touch secrets, workflows or code; provisioning itself happens through this "
            "cluster's own RBAC, not through the App."
        ),
        "hook_attributes": {"url": f"{PUBLIC_BASE_URL}/github-webhook"},
        "redirect_url": f"{PUBLIC_BASE_URL}/github-app-callback",
        # GitHub redirects here once an org admin finishes installing the App, instead of just
        # dropping them back on GitHub's own page - closes the loop into our own status/manage
        # view instead of leaving "did that actually work?" unanswered.
        "setup_url": f"{PUBLIC_BASE_URL}/manage",
        "public": False,
        # "repository" needs only Metadata:read (every App has that by default) to receive it -
        # confirmed against GitHub's own webhook-events reference, not assumed. The portal itself
        # only reads; the one write permission below is used by the cluster's reconciler (it signs
        # in as this App, see ciIntegrationDefaults.githubAppSecretName), not by this portal.
        "default_events": ["repository"],
        # "members: read" lets list_org_owners()/list_team_members() work (used to default- and
        # live-authorize /setup and /manage access) - an App already installed BEFORE this
        # permission was added needs an org admin to approve the permission change on GitHub
        # first (the same one-time consent GitHub requires for any permission grant); until
        # then those lookups just fail closed (empty), logged, never blocking anything else.
        # "contents: read" lets package discovery read Chart.yaml / Dockerfile / pyproject.toml
        # (same one-time approval on an already-installed App; until then the Packages page
        # shows the registry side and a banner for the source side).
        # "actions_variables: write" (repository "Variables") lets the reconciler write the
        # FORGEJO_OIDC_AUDIENCE / FORGEJO_OIDC_READ_AUDIENCE repository variables when a CIIntegration
        # has configureGithub: true. Repository-level only: no organization variables, no environments,
        # no secrets. An installation made before this was added needs an org owner to accept the
        # permission change ("Review request" on the installation); until then the reconciler gets 403.
        "default_permissions": {"metadata": "read", "members": "read", "contents": "read",
                                "actions_variables": "write"},
    }


def exchange_manifest_code(code: str) -> dict:
    req = urllib.request.Request(
        f"https://api.github.com/app-manifests/{code}/conversions",
        method="POST",
        headers={"Accept": "application/vnd.github+json"},
        data=b"",
    )
    with urllib.request.urlopen(req) as resp:
        return json.loads(resp.read())


def store_app_credentials(creds: dict) -> None:
    """`creds` is the normalized shape this receiver itself uses everywhere else - app_id,
    client_id, client_secret, webhook_secret, pem, slug - not GitHub's raw manifest-conversion
    response shape (which spells the first one `id`). Two callers build this dict differently
    (the manifest flow, from GitHub's response; manual import, straight from an admin's form)
    but both end up writing the exact same Secret shape through here."""
    # --from-literal (not --from-file) for pem: it's multi-line, and --from-file reads the
    # exact file content either way - but input_text can't double as "stdin for one Job AND a
    # file on disk" in one subprocess call, so build a literal apply manifest instead, same
    # idempotent apply (not create) this script already uses for CIIntegration CRs.
    secret = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": CREDENTIALS_SECRET_NAME, "namespace": RELEASE_NAMESPACE},
        "type": "Opaque",
        "stringData": {
            "app_id": str(creds["app_id"]),
            "client_id": creds["client_id"],
            "client_secret": creds["client_secret"],
            "webhook_secret": creds["webhook_secret"],
            "pem": creds["pem"],
            # Not secret (it's the App's public URL slug), but kept alongside the rest since
            # it's only ever needed right after app_id - lets install_url() below redirect
            # straight to this exact App's install page without a second GitHub API round
            # trip just to look the slug up again.
            "slug": creds["slug"],
        },
    }
    kube.get_kube().apply_secret(RELEASE_NAMESPACE, CREDENTIALS_SECRET_NAME, secret)


def delete_app_credentials() -> bool:
    """Forget the stored App credentials: deletes ONLY the credentials Secret, so /setup can
    configure a fresh App. Never touches CIIntegration CRs or GitHub itself. Idempotent: returns
    True when a Secret was deleted, False when there was none. Raises if the API call fails."""
    return kube.get_kube().delete_secret(RELEASE_NAMESPACE, CREDENTIALS_SECRET_NAME)


def install_url(known_slug: str | None = None) -> str:
    slug = known_slug if known_slug is not None else (read_credential("slug") or "").strip()
    return f"https://github.com/apps/{slug}/installations/new"


def resolve_org_ids(orgs) -> dict:
    """org login -> numeric GitHub id, via the plain public GET /orgs/{org} (no auth needed
    for a public org) - lets the confirmation page link each checkbox straight at that one
    org's own install-consent screen (?target_id=...) instead of GitHub's generic
    account-switcher, without this receiver ever holding a user token to do it as them.
    Best-effort: an org that fails to resolve (private, renamed, lookup error) just falls back
    to the generic install_url() for that checkbox - never blocks rendering the page."""
    ids = {}
    for org in orgs:
        try:
            req = urllib.request.Request(
                f"https://api.github.com/orgs/{org}", headers={"Accept": "application/vnd.github+json"}
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                ids[org] = json.loads(resp.read())["id"]
        except Exception:  # noqa: BLE001, S110 - best-effort, see docstring
            pass
    return ids


def install_url_for_org(org: str, org_ids: dict, known_slug: str | None = None) -> str:
    slug = known_slug if known_slug is not None else (read_credential("slug") or "").strip()
    org_id = org_ids.get(org)
    if org_id is None:
        return f"https://github.com/apps/{slug}/installations/new"
    return f"https://github.com/apps/{slug}/installations/new/permissions?target_id={org_id}"
