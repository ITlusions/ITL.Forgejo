"""What an integration's configuration page can change: parsing and validating the submitted form, and saying in
plain words what a change will do on the reconciler's next pass.

Pure functions over the spec dict, so the rules are testable without Kubernetes. A value of None in the returned
updates removes that key from the spec (see ciintegrations.patch_ciintegration_spec)."""

import re

from base.config.settings import AUDIENCE_GRACE_HOURS

OIDC_STRATEGIES = ("github-oidc", "forgejo-oidc")
EXTERNAL = "external-oidc"
EDITABLE_STRATEGIES = ["client-secret", "signed-jwt", "github-oidc", "forgejo-oidc"]
PROVIDERS = ["github", "forgejo", "gitlab"]
# The provider a strategy's tokens come from: the claim rules are written for exactly that platform.
PROVIDER_OF = {"github-oidc": "github", "forgejo-oidc": "forgejo"}

NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,100}$")
SCOPE_RE = re.compile(r"^[a-z_]+(:[a-z_]+)?(,[a-z_]+(:[a-z_]+)?)*$")
TEAM_RE = re.compile(r"^[A-Za-z0-9_.-]{1,50}$")
SECRET_RE = re.compile(r"^[a-z0-9]([-a-z0-9.]{0,251}[a-z0-9])?$")
KEY_RE = re.compile(r"^[A-Za-z0-9_.-]{1,253}$")
# What changes the claim rules, and with them the Authorized Integration Forgejo creates (it cannot be updated).
AUDIENCE_KEYS = ("scope", "repoName", "repoNames", "repoOrg", "authStrategy")


def repos_of(spec: dict) -> list:
    names = spec.get("repoNames") or []
    return list(names) if names else ([spec["repoName"]] if spec.get("repoName") else [])


def parse_repos(text: str) -> list:
    """One name per line, or comma / space separated. Duplicates are dropped, the order is canonical."""
    return sorted(dict.fromkeys(part for part in re.split(r"[\s,]+", text or "") if part))


def merged(spec: dict, updates: dict) -> dict:
    out = dict(spec)
    for key, value in updates.items():
        if value is None:
            out.pop(key, None)
        else:
            out[key] = value
    return out


def _flag(params: dict, key: str) -> bool:
    return key in params


def build_updates(params: dict, spec: dict, allowed_orgs=frozenset()) -> tuple[dict, list]:
    """(updates, problems). Fields that are absent from the form are left alone, so an older or partial form cannot
    wipe the repositories. Checkboxes are the exception: unchecked means off, as an HTML form can only say."""
    external = spec.get("authStrategy") == EXTERNAL
    problems: list = []
    strategy = EXTERNAL if external else (params.get("authStrategy", "").strip() or spec.get("authStrategy", ""))
    if not external and strategy not in EDITABLE_STRATEGIES:
        problems.append(f"authStrategy {strategy!r} is not one of {', '.join(EDITABLE_STRATEGIES)}")
    updates: dict = {"authStrategy": strategy}

    access = params.get("accessLevel", "write").strip() or "write"
    if access not in ("read", "write"):
        problems.append("accessLevel must be read or write")
    updates["accessLevel"] = access

    scope = params.get("scope", "").strip()
    if scope and not SCOPE_RE.match(scope):
        problems.append(f"scope {scope!r} is not a list of Forgejo scopes such as write:package")
    updates["scope"] = scope or None

    team = params.get("teamName", "").strip()
    if team and not TEAM_RE.match(team):
        problems.append(f"teamName {team!r} may only contain letters, digits, dot, dash and underscore (50 at most)")
    updates["teamName"] = team or None

    updates["configureGithub"] = _flag(params, "configureGithub")
    updates["configureForgejo"] = _flag(params, "configureForgejo")
    updates["skipReadAccess"] = _flag(params, "skipReadAccess")
    if external:
        # Nothing is ever written to the external platform, and its project, issuer and refs live in spec.oidc.
        updates.pop("configureGithub"), updates.pop("configureForgejo")
        return updates, problems

    provider = (params["repoProvider"].strip() if "repoProvider" in params else spec.get("repoProvider", "github")) or "github"
    if provider not in PROVIDERS:
        problems.append(f"repoProvider must be one of {', '.join(PROVIDERS)}")
    elif PROVIDER_OF.get(strategy) not in (None, provider):
        problems.append(f"{strategy} needs repoProvider {PROVIDER_OF[strategy]}, not {provider}")
    if "repoProvider" in params:
        updates["repoProvider"] = provider

    if "repoOrg" in params:
        org = params["repoOrg"].strip()
        if not NAME_RE.match(org):
            problems.append("repoOrg is required and may only contain letters, digits, dot, dash and underscore")
        elif allowed_orgs and org not in allowed_orgs and org != spec.get("repoOrg"):
            problems.append(f"repoOrg {org!r} is not in allowedOrgs")
        updates["repoOrg"] = org

    if "repos" in params:
        repos = parse_repos(params["repos"])
        bad = [r for r in repos if not NAME_RE.match(r)]
        if bad:
            problems.append("not a repository name: " + ", ".join(bad))
        if len(repos) > 1 and strategy not in OIDC_STRATEGIES:
            problems.append(f"{strategy} covers one repository; several need github-oidc or forgejo-oidc")
        if len(repos) > 50:
            problems.append("at most 50 repositories")
        if not repos and repos_of(spec) and "confirmOrgWide" not in params:
            problems.append("an empty repository list makes the identity org-wide: every repository of the organization, "
                            "including future ones. Tick the confirmation to do that on purpose")
        updates["repoName"] = repos[0] if len(repos) == 1 else None
        updates["repoNames"] = repos if len(repos) > 1 else None

    if strategy == "signed-jwt" and "certSecretName" in params:
        secret, key = params["certSecretName"].strip(), params.get("certSecretKey", "").strip() or "tls.crt"
        if not SECRET_RE.match(secret):
            problems.append("certSecretName must be the name of an existing Secret in this namespace")
        if not KEY_RE.match(key):
            problems.append("certSecretKey is not a valid key name")
        updates["signedJwt"] = {"certSecretName": secret, "certSecretKey": key}
    return updates, problems


def _same(before, after) -> bool:
    if isinstance(before, list) or isinstance(after, list):
        return sorted(before or []) == sorted(after or [])
    return (before or None) == (after or None)


def changed_keys(before: dict, updates: dict) -> list:
    """Keys of ``updates`` whose value differs from the current spec. A missing boolean counts as false."""
    out = []
    for key, value in updates.items():
        current = before.get(key)
        if isinstance(value, bool):
            current = bool(current)
        if not _same(current, value):
            out.append(key)
    return out


def effects(before: dict, updates: dict) -> list:
    """What this change does, in the reconciler's terms. One sentence each, empty when nothing changes."""
    keys = changed_keys(before, updates)
    if not keys:
        return []
    after = merged(before, updates)
    strategy, out = after.get("authStrategy", ""), []
    old_repos, new_repos = set(repos_of(before)), set(repos_of(after))

    if strategy in OIDC_STRATEGIES and any(k in keys for k in AUDIENCE_KEYS):
        line = ("A new audience is minted on the next pass (Forgejo cannot change an Authorized Integration); "
                f"the current one keeps working for {AUDIENCE_GRACE_HOURS} hours.")
        if after.get("configureGithub") and after.get("repoProvider") == "github":
            line += " The reconciler writes the new one to the GitHub variables of every repository in scope."
        else:
            line += " configureGithub is off: copy the new audience into the repository yourself."
        out.append(line)
    if old_repos - new_repos and strategy in OIDC_STRATEGIES:
        out.append("Removed repositories: " + ", ".join(sorted(old_repos - new_repos)) + ". The old Authorized Integration "
                   "cannot be deleted in Forgejo: a removed repository that still holds the old audience keeps access with it.")
    if new_repos - old_repos:
        out.append("Added repositories: " + ", ".join(sorted(new_repos - old_repos)) + ". A compromised workflow in any "
                   "repository of the identity can act as all of them.")
    if not new_repos and old_repos:
        out.append(f"Org-wide: every repository of {after.get('repoOrg', 'the organization')} can use this identity.")
    if "authStrategy" in keys:
        out.append(f"Strategy changes to {strategy}. The next pass provisions it; read the status afterwards.")
    if "accessLevel" in keys:
        out.append(f"The bot's team permission on each repository becomes {after.get('accessLevel')}.")
    if "configureGithub" in keys:
        out.append("The reconciler starts writing the audience variables to GitHub." if after.get("configureGithub")
                   else "The reconciler stops writing GitHub variables; those already written stay in the repositories.")
    if "configureForgejo" in keys:
        out.append("Forgejo-hosted repositories get the audience written to them." if after.get("configureForgejo")
                   else "Forgejo repositories are no longer updated.")
    if "skipReadAccess" in keys:
        out.append("No read audience is created." if after.get("skipReadAccess") else "A read audience is created next pass.")
    if "teamName" in keys:
        out.append("teamName only matters for an org-wide integration.")
    if "signedJwt" in keys:
        out.append("The reconciler registers the certificate from the named Secret.")
    return out
