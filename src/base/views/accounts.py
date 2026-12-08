"""Integration detail pages (/manage/accounts) and their POST handlers: edit, add repo, grant access, delete."""

import copy
import html
import re
import urllib.parse

from flask import Response

from base import layout
from base.config.settings import (
    ALLOWED_ORGS,
    AUDIENCE_GRACE_HOURS,
    DEFAULT_TEAM_NAME,
    HOMEPAGE_URL,
)
from base.portal import read_form, read_form_multi, require_manager, respond, show
from base.services import account_config, audit, ciintegrations
from base.services import identity as identity_service
from base.views import integration_sections as sections
from base.views.manage_common import HELPERS, query_params, render

ACCOUNT_TABS = [(key, label, icon) for key, label, icon, _group in sections.SECTIONS]
OIDC_STRATEGIES = ciintegrations.OIDC_STRATEGIES
EDITABLE_STRATEGIES = ["client-secret", "signed-jwt", "github-oidc", "forgejo-oidc"]
EXTERNAL_STRATEGY = "external-oidc"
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


def _edit_context(spec, name="") -> dict:
    # external-oidc is neither offered to other integrations nor switchable away: its spec.oidc block and the project
    # in repoOrg/repoName have no meaning for any other strategy, so the select is locked to the one value.
    external = spec.get("authStrategy") == EXTERNAL_STRATEGY
    bindings = identity_service.bindings_for_integration(name) if name else []
    binding = bindings[0] if bindings else None
    signed = spec.get("signedJwt") or {}
    return {"is_oidc": spec.get("authStrategy") in OIDC_STRATEGIES or external,
            "is_external": external, "strategies": [EXTERNAL_STRATEGY] if external else EDITABLE_STRATEGIES,
            "providers": account_config.PROVIDERS, "access": spec.get("accessLevel", "write"),
            "repos_text": "\n".join(account_config.repos_of(spec)), "grace_hours": AUDIENCE_GRACE_HOURS,
            "cert_secret": signed.get("certSecretName", ""), "cert_key": signed.get("certSecretKey", "tls.crt"),
            "binding": binding, "conflicts": identity_service.repo_conflicts(binding) if binding else [],
            "oidc_block": spec.get("oidc") or {}}


def _check_state(ok) -> str:
    return "none" if ok is None else "ok" if ok else "bad"


def _diagnose_context(name, spec, status, current_repos) -> dict:
    """Configuration checks from the CR (and GitHub for the App install) followed by the push/read results of
    the registry source; the suggested fixes only restate what a failed check says."""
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
    installed = None
    if spec.get("repoProvider") == "github":
        installed = layout.app_installed_on(spec.get("repoOrg", ""))
        checks.append((installed, "GitHub App installed on repo org",
                       spec.get("repoOrg", "") if installed else "not installed" if installed is False else "unknown"))
    rows = [{"state": _check_state(ok), "label": label, "value": str(value), "error": ""} for ok, label, value in checks]
    rows += sections.registry_checks(name)
    fixes = sections.suggested_fixes(rows, spec, status, bool(team_match))
    if installed is False:
        fixes.append({"title": "The GitHub App is not installed on this repo's org",
                      "detail": f"Install it on {spec.get('repoOrg', '')} so the reconciler and the webhook can see the repo."})
    return {"checks": rows, "fixes": fixes}


def _tab_context(tab, ns, name, cr, current_repos) -> dict:
    spec, status = cr.get("spec", {}), cr.get("status", {})
    if tab == "overview":
        return {**_overview_context(spec, status, current_repos), **sections.overview_extra(name, status)}
    if tab == "edit":
        return _edit_context(spec, name)
    if tab == "repo":
        return sections.repositories_context(spec, current_repos)
    if tab == "iam":
        bindings = identity_service.bindings_for_integration(name)
        return {**sections.iam_context(ns, name, spec, current_repos, HELPERS["account_url"]),
                "conflicts": identity_service.repo_conflicts(bindings[0]) if bindings else []}
    if tab == "identity":
        return sections.identity_context(name)
    if tab == "properties":
        return sections.properties_context(cr)
    if tab == "failures":
        return sections.failures_context(name)
    if tab == "activity":
        return sections.activity_context(name)
    if tab == "workflow":
        return _diagnostics_context(spec, status)
    return _diagnose_context(name, spec, status, current_repos)


def _scoped_sidebar(ns: str, name: str, active: str) -> str:
    """The integration's own navigation, replacing the portal's while on one of its pages: a way back to
    the list, then its sections. Same classes and ids as layout._sidebar_html, so the collapse button,
    the menu filter and the phone drawer keep working."""
    def link(key, label, icon):
        cls = "side-link active" if key == active else "side-link"
        current = ' aria-current="page"' if key == active else ""
        href = html.escape(layout._account_url(ns, name, "" if key == "overview" else key), quote=True)
        return (f'<a class="{cls}" href="{href}" title="{html.escape(label)}"{current}>'
                f'<i class="bi {icon}" aria-hidden="true"></i><span>{html.escape(label)}</span></a>')

    groups, current_group = [], None
    for key, label, icon, group in sections.SECTIONS:
        if not groups or group != current_group:
            groups.append((group, []))
            current_group = group
        groups[-1][1].append(link(key, label, icon))
    body = "".join(
        '<div class="side-group">' + (f'<div class="side-label">{group}</div>' if group else "") + "".join(items) + "</div>"
        for group, items in groups
    )
    return (
        '<nav class="sidebar" id="mainNav" aria-label="Integration">'
        '<button class="side-toggle" type="button" id="sideToggle" aria-pressed="false" aria-label="Collapse sidebar" title="Collapse sidebar">'
        '<i class="bi bi-chevron-bar-left" aria-hidden="true"></i><span>Collapse</span></button>'
        '<label class="side-filter"><i class="bi bi-search" aria-hidden="true"></i>'
        '<input type="search" id="sideFilter" placeholder="Filter menu" aria-label="Filter menu" autocomplete="off"></label>'
        '<div class="side-group"><a class="side-link side-back" href="/manage/integrations" title="All integrations">'
        '<i class="bi bi-chevron-left" aria-hidden="true"></i><span>All integrations</span></a></div>'
        + body
        + '<div class="side-empty" id="sideEmpty" hidden>No matching pages</div></nav>'
    )


_SIDEBAR_RE = re.compile(r'<nav class="sidebar" id="mainNav".*?</nav>', re.DOTALL)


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
    if tab not in sections.SECTION_KEYS:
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
        active_tab=tab, section_label=sections.SECTION_LABELS[tab],
        section_url=HELPERS["account_url"](ns, name, "" if tab == "overview" else tab),
        section_url_overview=HELPERS["account_url"](ns, name),
        tab_url=lambda key: HELPERS["account_url"](ns, name, key),
        pending_delete=pending_delete,
        deleted_by=annotations.get(DELETE_REQUESTED_BY_ANNOTATION, "?"),
        deleted_ago=layout._ago(annotations.get(DELETE_REQUESTED_AT_ANNOTATION, "")),
        bot_user=spec.get("forgejoUsername", ""),
        deletes_keycloak_client=spec.get("authStrategy") in ("client-secret", "signed-jwt"),
        spec=spec, status=status,
        **_tab_context(tab, ns, name, cr, current_repos),
    )
    page = layout._app_page(name, "integrations", identity, content, flash=flash, areas=("account",))
    # Inside one integration the sidebar is that integration's own navigation. layout has no hook for a custom
    # sidebar, so it is swapped in the finished page; the callable keeps re from reading group references.
    page = _SIDEBAR_RE.sub(lambda _m: _scoped_sidebar(ns, name, tab), page, count=1)
    return respond(200, page, content_type="text/html")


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
    current = ciintegrations.get_ciintegration(ns, name)
    if current is None:
        return render_account(identity, ns, name, "edit")        # the 404 page: there is nothing to edit
    before = copy.deepcopy(current.get("spec", {}))
    requested = params.get("authStrategy", "").strip()
    if requested and (before.get("authStrategy") == EXTERNAL_STRATEGY) != (requested == EXTERNAL_STRATEGY):
        return render_account(identity, ns, name, "edit", flash=(
            f"{name!r}: external-oidc cannot be switched to or from another strategy here (its project and issuer "
            "settings only exist for external-oidc). Create a new binding instead. Nothing done."))
    updates, problems = account_config.build_updates(params, before, ALLOWED_ORGS)
    if problems:
        return render_account(identity, ns, name, "edit", flash="not saved: " + "; ".join(problems) + ".")
    changed = [f"{k} → {updates[k]}" for k in account_config.changed_keys(before, updates)]
    consequences = " ".join(account_config.effects(before, updates))
    try:
        ciintegrations.patch_ciintegration_spec(ns, name, updates)
        audit.append_audit(identity, "Patched spec", f"{name}: {', '.join(changed) or 'no changes'}")
        flash =(f"saved {name!r} - takes effect on ci-integration-reconciler's next scheduled pass, not instantly."
                 + (f" {consequences}" if consequences else ""))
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
            return render_account(identity, origin_ns, origin_name, "iam", flash=message)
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


def handle_account_remove_access():
    """Removes one repo from an identity's coverage (a spec patch on that identity). The last repo of an
    identity cannot be removed: without repoNames/repoName the identity would become org-wide, which is the
    opposite of revoking, so that case is a delete instead."""
    identity = require_manager()
    if isinstance(identity, Response):
        return identity
    params = read_form()
    origin_ns, origin_name = params.get("ns", "").strip(), params.get("name", "").strip()
    target, repo = params.get("target", "").strip(), params.get("repo", "").strip()

    def done(message):
        if origin_ns and origin_name:
            return render_account(identity, origin_ns, origin_name, "iam", flash=message)
        return show("integrations", flash=message)

    if "|" not in target or not repo:
        return respond(400, "target and repo are required")
    target_ns, target_name = target.split("|", 1)
    cr = ciintegrations.get_ciintegration(target_ns, target_name)
    if cr is None:
        return done(f"{target_name!r} not found - nothing done.")
    spec = cr.get("spec", {})
    if spec.get("authStrategy") not in OIDC_STRATEGIES:
        return done(f"{target_name!r} uses {spec.get('authStrategy')!r}; only github-oidc/forgejo-oidc identities cover several repos. Nothing done.")
    update = ciintegrations.spec_without_repo(spec, repo)
    if update is None:
        return done(f"{repo!r} is the only repo {target_name!r} covers (or it does not cover it) - removing it would "
                    "not revoke anything. Delete the integration instead. Nothing done.")
    try:
        ciintegrations.patch_ciintegration_spec(target_ns, target_name, update)
        audit.append_audit(identity, "Removed repo access", f"{target_name} → {repo}")
        flash = (f"removed {repo!r} from {target_name!r} - it now covers {', '.join(update['repoNames'])}. Only the spec "
                 "changes here: what the reconciler revokes for the dropped repo is decided on its next scheduled pass.")
    except Exception as e:  # noqa: BLE001 - admin page, must still render
        flash = f"failed to remove {repo!r} from {target_name!r}: {e}"
    return done(flash)


def handle_accounts_delete_many():
    """Bulk delete from the integrations list. Same revoke-first deletion as a single delete; the typed
    confirmation is the number of integrations selected."""
    identity = require_manager()
    if isinstance(identity, Response):
        return identity
    picks = []
    for item in read_form_multi("item"):
        if "|" in item and item.strip() not in picks:
            picks.append(item.strip())
    if not picks:
        return show("integrations", flash="nothing selected - nothing deleted.")
    if read_form().get("confirm", "").strip() != str(len(picks)):
        return show("integrations", flash=f"the typed count didn't match the {len(picks)} selected - nothing deleted.")
    requested, skipped = [], []
    for item in picks:
        ns, name = item.split("|", 1)
        cr = ciintegrations.get_ciintegration(ns, name)
        annotations = (cr or {}).get("metadata", {}).get("annotations") or {}
        if cr is None or annotations.get(ciintegrations.DELETE_ANNOTATION) == "true":
            skipped.append(name)
            continue
        try:
            ciintegrations.request_ci_deletion(ns, name, identity)
            audit.append_audit(identity, "Requested deletion", name)
            requested.append(name)
        except Exception as e:  # noqa: BLE001 - admin page, report and carry on with the rest
            skipped.append(f"{name} ({e})")
    flash = (f"deletion requested for {len(requested)} integration{'s' if len(requested) != 1 else ''}"
             f"{': ' + ', '.join(requested) if requested else ''} - the reconciler revokes each one's access and removes it on its next run.")
    if skipped:
        flash += f" Skipped (not found, already being deleted or failed): {', '.join(skipped)}."
    return show("integrations", flash=flash)