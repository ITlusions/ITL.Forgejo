"""Integration detail pages (/manage/accounts) and their POST handlers: edit, add repo, grant access, delete."""

import re
import urllib.parse

from flask import Response

from base import layout
from base.config.settings import DEFAULT_TEAM_NAME, HOMEPAGE_URL
from base.portal import read_form, require_manager, respond, show
from base.services import audit, ciintegrations
from base.views.manage_common import HELPERS, query_params, render

ACCOUNT_TABS = [
    ("overview", "Overview", "bi-info-circle"),
    ("edit", "Configuration", "bi-pencil-square"),
    ("repo", "Repositories", "bi-folder2"),
    ("diagnose", "Diagnose", "bi-activity"),
]
OIDC_STRATEGIES = ("github-oidc", "forgejo-oidc")
EDITABLE_STRATEGIES = ["client-secret", "signed-jwt", "github-oidc", "forgejo-oidc"]
DELETE_REQUESTED_BY_ANNOTATION = "ci.itl.io/delete-requested-by"
DELETE_REQUESTED_AT_ANNOTATION = "ci.itl.io/delete-requested-at"

# Built by plain placeholder substitution, not an f-string or %-format: GitHub Actions' own
# ${{ }} expression syntax collides with both escaping schemes at once.
READ_ID_TOKEN_STEP = """
      - name: Get OIDC token (read)
        id: idtoken_read
        run: |
          T0=$(date +%s.%N)
          TOKEN=$(curl -sf -H "Authorization: bearer $ACTIONS_ID_TOKEN_REQUEST_TOKEN" \\
            "$ACTIONS_ID_TOKEN_REQUEST_URL&audience=__READ_AUDIENCE__" | jq -r .value)
          T1=$(date +%s.%N)
          echo "token_ms=$(echo "($T1 - $T0) * 1000" | bc)" >> "$GITHUB_OUTPUT"
          echo "::add-mask::$TOKEN"
          echo "token=$TOKEN" >> "$GITHUB_OUTPUT"
"""

WORKFLOW_TEMPLATE = """name: diagnose-__CLIENT_ID__
on: workflow_dispatch
permissions:
  id-token: write
  contents: read
jobs:
  diagnose:
    runs-on: ubuntu-latest
    steps:
      - name: Get OIDC token (write)
        id: idtoken_write
        run: |
          T0=$(date +%s.%N)
          TOKEN=$(curl -sf -H "Authorization: bearer $ACTIONS_ID_TOKEN_REQUEST_TOKEN" \\
            "$ACTIONS_ID_TOKEN_REQUEST_URL&audience=__WRITE_AUDIENCE__" | jq -r .value)
          T1=$(date +%s.%N)
          echo "token_ms=$(echo "($T1 - $T0) * 1000" | bc)" >> "$GITHUB_OUTPUT"
          echo "::add-mask::$TOKEN"
          echo "token=$TOKEN" >> "$GITHUB_OUTPUT"
__READ_ID_TOKEN_STEP__
      - name: Push a trivial image (timed)
        run: |
          T0=$(date +%s.%N)
          echo 'print("hello from __REPO_ORG__/__REPO_NAME__ diagnostics")' > hello.py
          printf 'FROM python:3.12-slim\\nCOPY hello.py /hello.py\\nCMD ["python","/hello.py"]\\n' > Dockerfile
          docker build -t __HOST__/__BOT__/diagnose-test:latest .
          echo "${{ steps.idtoken_write.outputs.token }}" | docker login __HOST__ -u x --password-stdin
          docker push __HOST__/__BOT__/diagnose-test:latest
          T1=$(date +%s.%N)
          echo "PUSH took $(echo "($T1 - $T0)" | bc)s (token acquisition: ${{ steps.idtoken_write.outputs.token_ms }}ms)"
      - name: Pull it back (timed)
        run: |
          docker rmi __HOST__/__BOT__/diagnose-test:latest || true
          T0=$(date +%s.%N)
          __READ_LOGIN_STEP__
          docker pull __HOST__/__BOT__/diagnose-test:latest
          T1=$(date +%s.%N)
          echo "PULL took $(echo "($T1 - $T0)" | bc)s__PULL_TIMING_SUFFIX__"
      - name: Set up Helm
        uses: azure/setup-helm@v4
      - name: Push and pull a trivial Helm chart (timed)
        run: |
          helm create diagnose-chart >/dev/null
          helm package diagnose-chart >/dev/null
          T0=$(date +%s.%N)
          echo "${{ steps.idtoken_write.outputs.token }}" | helm registry login __HOST__ -u x --password-stdin
          helm push diagnose-chart-*.tgz oci://__HOST__/__BOT__
          T1=$(date +%s.%N)
          echo "HELM PUSH took $(echo "($T1 - $T0)" | bc)s"
          rm -rf diagnose-chart diagnose-chart-*.tgz
          T0=$(date +%s.%N)
          # "helm create" always scaffolds version 0.1.0 by default - no need to parse it back
          # out of a file already deleted above.
          helm pull oci://__HOST__/__BOT__/diagnose-chart --version 0.1.0
          T1=$(date +%s.%N)
          echo "HELM PULL took $(echo "($T1 - $T0)" | bc)s"
      - name: Summary
        run: |
          echo "### Diagnostics for __CLIENT_ID__" >> "$GITHUB_STEP_SUMMARY"
          echo "Docker push/pull and Helm push/pull both succeeded against __HOST__ - see step logs above for exact timings." >> "$GITHUB_STEP_SUMMARY"
"""


def _repo_label_of(spec: dict) -> str:
    return layout._ci_repo_label({"repoOrg": spec.get("repoOrg", ""), "repoName": spec.get("repoName"),
                                  "repoNames": spec.get("repoNames")})


def _build_workflow(spec: dict, status: dict) -> str:
    audience = status.get("audience", "")
    read_audience = status.get("readAudience", "")
    forgejo_host = HOMEPAGE_URL.replace("https://", "").replace("http://", "")
    read_login_step = (
        'echo "${{ steps.idtoken_read.outputs.token }}" | docker login __HOST__ -u x --password-stdin'
        if read_audience else "# no read:package companion audience on this account - reusing the write token to pull"
    )
    pull_timing_suffix = ' (token acquisition: ${{ steps.idtoken_read.outputs.token_ms }}ms)' if read_audience else ""
    read_id_token_step = READ_ID_TOKEN_STEP if read_audience else ""
    # Sub-templates are substituted in FIRST: they carry their own __HOST__/__READ_AUDIENCE__
    # placeholders, which must still be live when the generic passes run below.
    return (
        WORKFLOW_TEMPLATE
        .replace("__READ_ID_TOKEN_STEP__", read_id_token_step)
        .replace("__READ_LOGIN_STEP__", read_login_step)
        .replace("__CLIENT_ID__", spec.get("clientId", ""))
        .replace("__WRITE_AUDIENCE__", audience)
        .replace("__READ_AUDIENCE__", read_audience)
        .replace("__REPO_ORG__", spec.get("repoOrg", ""))
        .replace("__REPO_NAME__", spec.get("repoName", ""))
        .replace("__HOST__", forgejo_host)
        .replace("__BOT__", spec.get("forgejoUsername", ""))
        .replace("__PULL_TIMING_SUFFIX__", pull_timing_suffix)
    )


def _diagnostics_context(spec: dict, status: dict) -> dict:
    strategy = spec.get("authStrategy", "")
    context = {"strategy": strategy, "repo_org": spec.get("repoOrg", ""), "repo_name": spec.get("repoName", ""),
               "is_github": strategy == "github-oidc"}
    if strategy not in OIDC_STRATEGIES:
        return {**context, "diagnostics_mode": "unsupported"}
    if status.get("phase") != "Ready":
        return {**context, "diagnostics_mode": "not_ready"}
    return {**context, "diagnostics_mode": "workflow", "workflow": _build_workflow(spec, status)}


def _overview_context(spec, status, current_repos) -> dict:
    access = spec.get("accessLevel", "write")
    team = (f"per-repo team · {access}" if current_repos
            else f"{spec.get('teamName') or DEFAULT_TEAM_NAME} · org-wide")
    return {
        "team": team, "repo": _repo_label_of(spec), "read_audience": status.get("readAudience", ""),
        "message": status.get("message") or "",
    }


def _edit_context(spec) -> dict:
    return {"is_oidc": spec.get("authStrategy") in OIDC_STRATEGIES, "strategies": EDITABLE_STRATEGIES,
            "access": spec.get("accessLevel", "write")}


def _repo_context(ns, name, spec, current_repos) -> dict:
    """Which identities cover this integration's repo(s), plus the two ways to change that: widen
    THIS identity to another repo, or grant ANOTHER existing identity access to one of its repos.
    Both use the repoNames-folding rule (github-oidc/forgejo-oidc only)."""
    all_cis = ciintegrations.list_ciintegrations()
    rows = []
    for repo in current_repos:
        for ci in all_cis:
            if ci["repoName"] == repo or repo in ci["repoNames"]:
                rows.append({
                    "repo": repo, "name": ci["name"], "auth": ci["authStrategy"],
                    "is_self": (ci["namespace"], ci["name"]) == (ns, name),
                    "level": ci.get("accessLevel", "write"),
                    "url": HELPERS["account_url"](ci["namespace"], ci["name"], "repo"),
                })
    grantable = sorted(
        (ci for ci in all_cis if (ci["namespace"], ci["name"]) != (ns, name) and ci["authStrategy"] in OIDC_STRATEGIES),
        key=lambda c: c["name"],
    )
    return {
        "rows": rows, "grantable": grantable, "current_repos": current_repos,
        "can_grant": bool(current_repos and grantable),
        "is_oidc": spec.get("authStrategy") in OIDC_STRATEGIES,
        "repo_org": spec.get("repoOrg", ""), "auth_strategy": spec.get("authStrategy", ""),
    }


def _diagnose_context(spec, status, current_repos) -> dict:
    message = status.get("message") or ""
    phase = status.get("phase") or "Pending"
    checks = [
        (phase == "Ready", "CR phase", phase),
        (bool(status.get("audience")), "Authorized Integration audience set", status.get("audience") or "missing"),
    ]
    team_match = re.search(r"member of (\S+)", message)
    checks.append((bool(team_match), "Bot is on its Forgejo team",
                   team_match.group(1) if team_match else "not confirmed by last reconcile"))
    if current_repos:
        repo_missing = "doesn't exist on Forgejo yet" in message
        checks.append((not repo_missing, "Repo attached to its per-repo team",
                       "repo not on Forgejo yet" if repo_missing else "attached"))
    if spec.get("repoProvider") == "github":
        installed = layout.app_installed_on(spec.get("repoOrg", ""))
        checks.append((installed, "GitHub App installed on repo org",
                       spec.get("repoOrg", "") if installed else "not installed" if installed is False else "unknown"))
    return {
        "checks": [{"ok": ok, "label": label, "value": str(value)} for ok, label, value in checks],
        **_diagnostics_context(spec, status),
    }


def _tab_context(tab, ns, name, spec, status, current_repos) -> dict:
    if tab == "overview":
        return _overview_context(spec, status, current_repos)
    if tab == "edit":
        return _edit_context(spec)
    if tab == "repo":
        return _repo_context(ns, name, spec, current_repos)
    return _diagnose_context(spec, status, current_repos)


def _open_repo_url(spec: dict) -> str:
    """Only when the CR points at exactly one real repo: a multi-repo or org-wide identity has no
    single page to open."""
    provider = spec.get("repoProvider", "github")
    if not (spec.get("repoName") and provider in ("github", "forgejo")):
        return ""
    base = "https://github.com" if provider == "github" else HOMEPAGE_URL.rstrip("/")
    return f'{base}/{urllib.parse.quote(spec.get("repoOrg", ""))}/{urllib.parse.quote(spec["repoName"])}'


def render_account(identity: str, ns: str, name: str, tab: str = "overview", flash: str = ""):
    """Integration detail: this one's tab menu and the tab content. Tabs are real sub-pages (?tab=)."""
    cr = ciintegrations.get_ciintegration(ns, name)
    if cr is None:
        return respond(404, f"CIIntegration {name!r} not found in namespace {ns!r}")
    if tab not in {t[0] for t in ACCOUNT_TABS}:
        tab = "overview"
    spec, status = cr.get("spec", {}), cr.get("status", {})
    repo_names = spec.get("repoNames") or []
    current_repos = repo_names or ([spec.get("repoName")] if spec.get("repoName") else [])
    annotations = cr.get("metadata", {}).get("annotations") or {}
    pending_delete = annotations.get(ciintegrations.DELETE_ANNOTATION) == "true"
    provider = spec.get("repoProvider", "github")

    content = render(
        "account_detail.html",
        ns=ns, name=name, tab_template=f"account_tab_{tab}.html",
        phase=status.get("phase", ""),
        repo_label=_repo_label_of(spec),
        provider_icon={"github": "bi-github", "gitlab": "bi-gitlab"}.get(provider, "bi-git"),
        open_repo_url=_open_repo_url(spec),
        active_tab=tab,
        tabs=[(key, label, HELPERS["account_url"](ns, name, key), icon) for key, label, icon in ACCOUNT_TABS],
        pending_delete=pending_delete,
        deleted_by=annotations.get(DELETE_REQUESTED_BY_ANNOTATION, "?"),
        deleted_ago=layout._ago(annotations.get(DELETE_REQUESTED_AT_ANNOTATION, "")),
        bot_user=spec.get("forgejoUsername", ""),
        deletes_keycloak_client=spec.get("authStrategy") in ("client-secret", "signed-jwt"),
        spec=spec, status=status,
        **_tab_context(tab, ns, name, spec, status, current_repos),
    )
    return respond(200, layout._app_page(name, "integrations", identity, content, flash=flash, areas=("account",)),
                   content_type="text/html")


def account_detail():
    identity = require_manager()
    if isinstance(identity, Response):
        return identity
    query = query_params()
    return render_account(identity, query.get("ns", ""), query.get("name", ""), query.get("tab", "overview"))


def handle_account_edit():
    identity = require_manager()
    if isinstance(identity, Response):
        return identity
    params = read_form()
    ns, name = params.get("ns", "").strip(), params.get("name", "").strip()
    if not ns or not name:
        return respond(400, "ns and name are both required")
    updates = {
        "authStrategy": params.get("authStrategy", "").strip(),
        "scope": params.get("scope", "").strip(),
        "teamName": params.get("teamName", "").strip(),
        "accessLevel": params.get("accessLevel", "write").strip() or "write",
        "configureGithub": "configureGithub" in params,
        "configureForgejo": "configureForgejo" in params,
        "skipReadAccess": "skipReadAccess" in params,
    }
    before = (ciintegrations.get_ciintegration(ns, name) or {}).get("spec", {})
    try:
        ciintegrations.patch_ciintegration_spec(ns, name, updates)
        changed = [f"{k} → {v}" for k, v in updates.items() if before.get(k, False if isinstance(v, bool) else "") != v]
        audit.append_audit(identity, "Patched spec", f"{name}: {', '.join(changed) or 'no changes'}")
        flash = f"saved {name!r} - takes effect on ci-integration-reconciler's next scheduled pass, not instantly."
    except Exception as e:  # noqa: BLE001 - admin page, must still render
        flash = f"failed to save {name!r}: {e}"
    return render_account(identity, ns, name, "edit", flash=flash)


def handle_account_add_repo():
    identity = require_manager()
    if isinstance(identity, Response):
        return identity
    params = read_form()
    ns, name, new_repo = params.get("ns", "").strip(), params.get("name", "").strip(), params.get("repo", "").strip()
    if not ns or not name or not new_repo:
        return respond(400, "ns, name, and repo are all required")
    cr = ciintegrations.get_ciintegration(ns, name)
    if cr is None:
        return render_account(identity, ns, name, "repo", flash=f"{name!r} not found - nothing done.")
    spec = cr.get("spec", {})
    if spec.get("authStrategy") not in OIDC_STRATEGIES:
        return render_account(identity, ns, name, "repo", flash=(
            f"{name!r} uses {spec.get('authStrategy')!r}, which needs one dedicated "
            "Keycloak client per repo - switch its Auth strategy to github-oidc/"
            "forgejo-oidc first if you want multi-repo claim-matching. Nothing done."
        ))
    # Folds the existing single repoName into repoNames rather than dropping it: the two are
    # mutually exclusive per the CRD, so the CR moves to the plural form on its first added repo.
    current = set(spec.get("repoNames") or [])
    if spec.get("repoName"):
        current.add(spec["repoName"])
    current.add(new_repo)
    try:
        ciintegrations.patch_ciintegration_spec(ns, name, {"repoNames": sorted(current), "repoName": None})
        audit.append_audit(identity, "Added repo", f"{name} → {new_repo}")
        flash = (
            f"added {new_repo!r} to {name!r} - now covers {', '.join(sorted(current))}. "
            "Takes effect on ci-integration-reconciler's next scheduled pass, not instantly."
        )
    except Exception as e:  # noqa: BLE001 - admin page, must still render
        flash = f"failed to add {new_repo!r} to {name!r}: {e}"
    return render_account(identity, ns, name, "repo", flash=flash)


def handle_account_grant_access():
    """Grants an EXISTING identity (picked from a dropdown, never a new CR) access to a repo another
    identity already covers, using the same repoNames-folding rule as add-repo, and sets accessLevel
    on the target so the per-repo team grants read vs write."""
    identity = require_manager()
    if isinstance(identity, Response):
        return identity
    params = read_form()
    target = params.get("target", "").strip()
    repo = params.get("repo", "").strip()
    access_level = params.get("accessLevel", "write").strip() or "write"
    origin_ns, origin_name = params.get("ns", "").strip(), params.get("name", "").strip()

    def done(message):
        if origin_ns and origin_name:
            return render_account(identity, origin_ns, origin_name, "repo", flash=message)
        return show("integrations", flash=message)

    if "|" not in target or not repo:
        return respond(400, "target and repo are required")
    target_ns, target_name = target.split("|", 1)
    cr = ciintegrations.get_ciintegration(target_ns, target_name)
    if cr is None:
        return done(f"{target_name!r} not found - nothing done.")
    spec = cr.get("spec", {})
    if spec.get("authStrategy") not in OIDC_STRATEGIES:
        return done(
            f"{target_name!r} uses {spec.get('authStrategy')!r}, which needs one "
            "dedicated Keycloak client per repo - switch its Auth strategy to "
            "github-oidc/forgejo-oidc first. Nothing done."
        )
    current = set(spec.get("repoNames") or [])
    if spec.get("repoName"):
        current.add(spec["repoName"])
    current.add(repo)
    try:
        ciintegrations.patch_ciintegration_spec(target_ns, target_name, {
            "repoNames": sorted(current), "repoName": None, "accessLevel": access_level,
        })
        audit.append_audit(identity, "Granted access", f"{target_name} → {repo} ({access_level})")
        flash = (
            f"granted {target_name!r} {access_level} access to {repo!r} - now covers "
            f"{', '.join(sorted(current))}. Takes effect on ci-integration-reconciler's "
            "next scheduled pass, not instantly."
        )
    except Exception as e:  # noqa: BLE001 - admin page, must still render
        flash = f"failed to grant {target_name!r} access to {repo!r}: {e}"
    return done(flash)


def handle_account_delete():
    identity = require_manager()
    if isinstance(identity, Response):
        return identity
    params = read_form()
    ns, name = params.get("ns", "").strip(), params.get("name", "").strip()
    if params.get("confirm", "").strip() != name or not name:
        return render_account(identity, ns, name, "overview", flash="the typed name didn't match - nothing deleted.")
    try:
        ciintegrations.request_ci_deletion(ns, name, identity)
        audit.append_audit(identity, "Requested deletion", name)
        flash = (f"deletion of {name!r} requested - the reconciler removes the bot from its teams, disables it, "
                 "deletes its Keycloak client and then the CR on its next run (every few minutes).")
    except Exception as e:  # noqa: BLE001 - admin page, must still render
        flash = f"failed to request deletion of {name!r}: {e}"
    return show("integrations", flash=flash)
