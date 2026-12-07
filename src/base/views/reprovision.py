"""Manual re-provisioning of repos that predate the App install or whose webhook was missed."""

from flask import Response

from base.config.settings import ALLOWED_ORGS, SKIP_ARCHIVED
from base.portal import page, read_form_multi, require_manager, show
from base.services import audit, ciintegrations, github
from base.services import reprovision as repo_lookup
from base.views.manage_common import render


def load_groups() -> tuple:
    """(repo_count, groups) for the picker, one group per allowed org the App can see repos in. Shared with
    the Integrations list, which shows the same picker in a flyout and posts to /manage/reprovision.

    Looked up live from GitHub rather than free-text inputs, which removes the chance of a typo
    silently no-oping provision_repo()'s own ALLOWED_ORGS check. provision_repo() derives the CR
    name from the repo name, so "already onboarded" is exactly "a CR with that name exists". An archived
    repo is marked ``skipped`` when skipArchived is on: the webhook handler skips those, so re-provisioning
    must not quietly create an integration for one."""
    existing = {ci["name"] for ci in ciintegrations.list_ciintegrations()}
    repo_count, groups = 0, []
    for org in sorted(ALLOWED_ORGS):
        repos = repo_lookup.list_org_repos(org)
        if repos is None:  # flags unavailable: fall back to the plain name list, nothing is marked archived
            repos = [{"name": name, "archived": False} for name in github.list_installation_repos(org)]
        if not repos:
            continue
        repo_count += len(repos)
        groups.append({
            "org": org,
            "repos": [{"name": r["name"], "onboarded": f"{ciintegrations.slugify(r['name'])}-ci" in existing,
                       "archived": r["archived"], "skipped": r["archived"] and SKIP_ARCHIVED} for r in repos],
        })
    return repo_count, groups


@page("reprovision", "Re-provision")
def render_reprovision(identity: str, query: dict) -> str:
    repo_count, groups = load_groups()
    return render("reprovision_page.html", repo_count=repo_count, groups=groups)


def _archived_names(org: str, cache: dict):
    """Archived repo names of ``org`` (one lookup per org per request), or None when unknown."""
    if org not in cache:
        repos = repo_lookup.list_org_repos(org)
        cache[org] = None if repos is None else {r["name"] for r in repos if r["archived"]}
    return cache[org]


def handle_reprovision():
    identity = require_manager()
    if isinstance(identity, Response):
        return identity
    selected = read_form_multi("org_repo")
    if not selected:
        return show("reprovision", flash="pick at least one repo from the dropdown - nothing done.")
    results = []
    archived_cache: dict = {}
    for org_repo in selected:
        org_repo = org_repo.strip()
        if "/" not in org_repo:
            results.append(f"{org_repo!r}: skipped, not a valid org/repo value")
            continue
        org, repo = org_repo.split("/", 1)
        if org not in ALLOWED_ORGS:
            # Same trust boundary as the webhook handler's own ALLOWED_ORGS check: a manual admin
            # action still must not reach outside what this receiver is configured to manage.
            results.append(f"{org}/{repo}: skipped, {org!r} is not in allowedOrgs {sorted(ALLOWED_ORGS)}")
            continue
        if SKIP_ARCHIVED and repo in (_archived_names(org, archived_cache) or ()):
            results.append(f"{org}/{repo}: skipped, archived (skipArchived is on)")
            continue
        try:
            created, message = github.provision_repo(org, repo)
            if created:
                audit.append_audit(identity, "Re-provisioned", f"{org}/{repo}")
        except Exception as e:  # noqa: BLE001 - admin page, must still render
            message = f"failed: {e}"
        results.append(f"{org}/{repo}: {message}")
    return show("reprovision", flash=" | ".join(results))
