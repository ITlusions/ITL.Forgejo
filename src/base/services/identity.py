"""Identity: workload identity bindings derived from the real CIIntegration resources.

A github-oidc / forgejo-oidc CIIntegration IS a Job-mode binding: Forgejo trusts the CI provider's ambient OIDC
token directly through an Authorized Integration, whose claim rules are what the crd-path reconciler creates
(charts/itl-forgejo/scripts/ci-integrations/crd-path/reconcile_ci_integrations.py, _OidcStrategy and subclasses):

    github-oidc   one repo   --claim-eq      repository=<repoOrg>/<repo>
                  few repos  --claim-in      repository=<repoOrg>/<a>,<repoOrg>/<b>
                  org-wide   --claim-eq      repository_owner=<repoOrg>
    forgejo-oidc  one repo   --claim-glob    sub=repo:<repoOrg>/<repo>:*
                  few repos  --claim-glob-in sub=repo:<repoOrg>/<a>:*,repo:<repoOrg>/<b>:*
                  org-wide   --claim-glob    sub=repo:<repoOrg>/*:*

external-oidc (GitLab first) is the same kind of binding with a PRESET table instead of a fixed issuer: the issuer
comes from spec.oidc.issuer (it must be on the operator allow-list) and the rules are the preset's:

    external-oidc one project  --claim-eq      project_path=<repoOrg>/<repoName>
                  protected    --claim-eq      ref_protected=true            (unless requireProtectedRef is false)
                  ref filter   --claim-glob    ref=<pattern>  /  --claim-glob-in ref=<p1>,<p2>  (refPatterns)

plus the issuer and the Forgejo-generated audience (status.audience; status.readAudience for the read:package
companion). repoName wins over repoNames, exactly like the reconciler. Nothing here is invented: no last-used data
exists, and runner_environment / fork pull requests are not enforced by any rule, so they are never evaluated.
"""

import hashlib
import json
import re
import threading
from urllib.parse import urlsplit

from base.config.settings import (
    ALLOWED_ORGS,
    CR_NAMESPACE,
    DEFAULT_CONFIGURE_GITHUB,
    DEFAULT_SCOPE,
    DEFAULT_TEAM_NAME,
    EXTERNAL_OIDC_ALLOWED_ISSUERS,
    HOMEPAGE_URL,
)
from base.services import audit, ciintegrations, kube, nav_counts

STRATEGIES = {
    "github-oidc": {"issuer": "https://token.actions.githubusercontent.com", "provider": "github",
                    "label": "GitHub Actions", "claim": "repository"},
    "forgejo-oidc": {"issuer": "urn:forgejo:authorized-integrations:actions", "provider": "forgejo",
                     "label": "Forgejo Actions", "claim": "sub"},
}
ISSUER_LABELS = {meta["issuer"]: meta["label"] for meta in STRATEGIES.values()}

# External CI platforms. ONE table: the claim names below are from the GitLab ID token docs and are UNVERIFIED against
# the operator's GitLab version, so a wrong name is corrected here and nowhere else. The reconciler keeps its own copy
# (it ships as a separate ConfigMap script); both must say the same.
EXTERNAL = "external-oidc"
DEFAULT_PRESET = "gitlab"
PRESETS = {
    "gitlab": {
        "label": "GitLab CI", "provider": "gitlab",
        "project_claim": "project_path",          # exact match, e.g. acme/payments-lib
        "protected_claim": "ref_protected",       # the string "true" for a protected branch or tag
        "protected_value": "true",
        "ref_claim": "ref",                       # branch or tag name, matched with * globs
        "id_token_keyword": "id_tokens",
        # Claims GitLab sends that no rule looks at: shown in Test and use, never allowed to change the verdict.
        "not_enforced": ("ref_type", "pipeline_source", "environment", "user_login", "runner_environment"),
        "sample": {"ref": "main", "ref_type": "branch", "pipeline_source": "push", "environment": "",
                   "user_login": "ci-user", "runner_environment": "gitlab-hosted"},
    },
}
# How the audience reaches the external party. One entry per spec.oidc.delivery value: a future automated round trip
# is a new entry (and a new reconciler branch), not another if on the strategy. "writes_external" is the guard the
# portal checks before it would ever call an external platform; today no mode does, and the portal never calls one.
DEFAULT_DELIVERY = "manual"
DELIVERY = {
    "manual": {"label": "manual", "writes_external": False,
               "sentence": "Ready means the identity exists on Forgejo. The audience still has to be handed to the "
                           "external party, who puts it into the job (nothing is written to the external platform)."},
}
MAX_REF_PATTERNS = 10
REF_PATTERN_RE = re.compile(r"^[A-Za-z0-9._/*-]{1,128}$")
ISSUER_NOT_ALLOWED = "issuer not on the allow-list"
EXTERNAL_DISABLED_REASON = ("No issuer is on the allow-list (ciIntegrationController.externalOidc.allowedIssuers is "
                            "empty), so external CI bindings are switched off.")

# Why each artboard option that has no backend is not offered. Shown next to the disabled control.
UNAVAILABLE = {
    "Kubernetes target": "No Kubernetes RBAC mapping exists; bindings only reach Forgejo teams.",
    "OpenBao target": "No OpenBao role mapping exists in this stack.",
    "Pod mode": "Runner pod identity is not implemented; only Job (workflow OIDC token) bindings exist.",
    "Entity type subject": "GitHub tokens are matched on the repository claim, so environment, branch and tag "
                           "cannot be pinned; the reconciler creates repository-level rules only.",
    "Require self-hosted runner": "Nothing enforces runner_environment, so the option would be a lie.",
    "Block fork pull requests": "Nothing enforces fork pull request checks, so the option would be a lie.",
}

SAMPLE_REF = "refs/heads/main"
PROJECT_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
NAME_RE = re.compile(r"^[a-z0-9]([-a-z0-9]{0,60}[a-z0-9])?$")
REPO_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
SCOPE_KINDS = ("single", "several", "org")


def _read_items() -> tuple[list, str]:
    """(items, error): an unreadable source is an error string, never a silently empty list."""
    try:
        return kube.get_kube().list_custom_objects(kube.CI_GROUP, kube.CI_VERSION, kube.CI_PLURAL, CR_NAMESPACE), ""
    except Exception as e:  # noqa: BLE001 - the page shows the error instead of a false "no bindings"
        return [], str(e) or e.__class__.__name__


# -- rules -----------------------------------------------------------------------------------------------------


def external_config(spec: dict) -> dict:
    """The spec.oidc block as the binding uses it. requireProtectedRef is on unless it is explicitly false."""
    oidc = spec.get("oidc") or {}
    return {"issuer": str(oidc.get("issuer") or ""), "preset": oidc.get("preset") or DEFAULT_PRESET,
            "require_protected": oidc.get("requireProtectedRef", True) is not False,
            "delivery": oidc.get("delivery") or DEFAULT_DELIVERY,
            "ref_patterns": [str(p) for p in oidc.get("refPatterns") or []]}


def external_rules(preset: str, project_path: str, require_protected: bool, ref_patterns: list) -> list[dict]:
    """The claim rules of an external-oidc binding. Several ref patterns use --claim-glob-in (Forgejo's OR of
    globs, the same flag forgejo-oidc uses for several repositories), never several --claim-glob flags, which would
    AND and reject everything."""
    table = PRESETS[preset]
    rules = [{"flag": "--claim-eq", "kind": "eq", "claim": table["project_claim"], "values": [project_path]}]
    if require_protected:
        rules.append({"flag": "--claim-eq", "kind": "eq", "claim": table["protected_claim"],
                      "values": [table["protected_value"]]})
    if len(ref_patterns) == 1:
        rules.append({"flag": "--claim-glob", "kind": "glob", "claim": table["ref_claim"], "values": list(ref_patterns)})
    elif ref_patterns:
        rules.append({"flag": "--claim-glob-in", "kind": "glob_in", "claim": table["ref_claim"],
                      "values": list(ref_patterns)})
    return rules


def claim_rules(strategy: str, repo_org: str, repo_name: str, repo_names: list, oidc: dict | None = None) -> list[dict]:
    """The Authorized Integration claim rules the reconciler creates for this spec. ``kind`` is eq, in, glob or
    glob_in; ``values`` is the list the claim is matched against. ``oidc`` is external_config() of the spec."""
    if strategy == EXTERNAL:
        config = oidc or external_config({})
        if config["preset"] not in PRESETS or not repo_org or not repo_name:
            return []
        return external_rules(config["preset"], f"{repo_org}/{repo_name}", config["require_protected"],
                              config["ref_patterns"])
    if strategy == "github-oidc":
        if repo_name:
            return [{"flag": "--claim-eq", "kind": "eq", "claim": "repository", "values": [f"{repo_org}/{repo_name}"]}]
        if repo_names:
            return [{"flag": "--claim-in", "kind": "in", "claim": "repository",
                     "values": [f"{repo_org}/{r}" for r in repo_names]}]
        return [{"flag": "--claim-eq", "kind": "eq", "claim": "repository_owner", "values": [repo_org]}]
    if strategy == "forgejo-oidc":
        if repo_name:
            return [{"flag": "--claim-glob", "kind": "glob", "claim": "sub", "values": [f"repo:{repo_org}/{repo_name}:*"]}]
        if repo_names:
            return [{"flag": "--claim-glob-in", "kind": "glob_in", "claim": "sub",
                     "values": [f"repo:{repo_org}/{r}:*" for r in repo_names]}]
        return [{"flag": "--claim-glob", "kind": "glob", "claim": "sub", "values": [f"repo:{repo_org}/*:*"]}]
    return []


def glob_match(pattern: str, value: str) -> bool:
    """``*`` matches any run of characters (including ':' and '/'); everything else is literal."""
    regex = ".*".join(re.escape(part) for part in pattern.split("*"))
    return re.fullmatch(regex, value, re.DOTALL) is not None


def rule_matches(rule: dict, claims: dict) -> bool:
    value = claims.get(rule["claim"])
    if not isinstance(value, str) or value == "":
        return False
    if rule["kind"] in ("eq", "in"):
        return value in rule["values"]
    return any(glob_match(pattern, value) for pattern in rule["values"])


def rule_text(rule: dict) -> str:
    op = {"eq": "=", "in": "in", "glob": "matches", "glob_in": "matches any of"}[rule["kind"]]
    values = rule["values"][0] if len(rule["values"]) == 1 else "{" + ", ".join(rule["values"]) + "}"
    return f"{rule['claim']} {op} {values}"


def normalize_issuer(issuer: str) -> str:
    """Exact comparison form: surrounding blanks and ONE trailing slash removed, nothing else."""
    issuer = issuer.strip()
    return issuer.removesuffix("/")


def allowed_issuers() -> list[str]:
    return [normalize_issuer(i) for i in EXTERNAL_OIDC_ALLOWED_ISSUERS if normalize_issuer(i)]


def issuer_allowed(issuer: str) -> bool:
    return bool(issuer) and normalize_issuer(issuer) in allowed_issuers()


def external_enabled() -> bool:
    """External CI bindings can only be created when the operator allow-list is non-empty (fail closed)."""
    return bool(allowed_issuers())


# -- bindings --------------------------------------------------------------------------------------------------


TEAM_NAME_LIMIT = 30  # Forgejo's team-name limit


def external_team_name(access_level: str, group_path: str, project: str) -> str:
    """The per-project Forgejo team of an external-oidc binding. A pure port of external_team_name() in
    charts/itl-forgejo/scripts/ci-integrations/crd-path/reconcile_ci_integrations.py (the chart script ships as a
    separate ConfigMap file, so it is not imported): ci-<level>-<slug(project) cut to fit>-<first 6 hex of
    sha256("<group_path>/<project>")>, at most 30 characters. The hash keeps acme/api and other/api apart."""
    digest = hashlib.sha256(f"{group_path}/{project}".encode()).hexdigest()[:6]
    prefix = f"ci-{access_level}-"
    room = TEAM_NAME_LIMIT - len(prefix) - len(digest) - 1
    return f"{prefix}{ciintegrations.slugify(project)[:room].strip('-')}-{digest}"


def _targets(spec: dict, repos: list) -> list[dict]:
    """The Forgejo teams the reconciler puts the bot in. Per-repo scope: one team per (repo, accessLevel) in
    repoOrg (ensure_repo_team_membership); org-wide: spec.teamName in spec.org, which the reconciler creates
    with permission read but repo.packages write (ensure_team_membership)."""
    if repos:
        level = spec.get("accessLevel") or "write"
        return [{"org": spec.get("repoOrg", ""), "team": f"ci-{level}-{ciintegrations.slugify(r)}", "access": level,
                 "repo": r, "note": ""} for r in repos]
    return [{"org": spec.get("org", ""), "team": spec.get("teamName") or DEFAULT_TEAM_NAME, "access": "write",
             "repo": "*", "note": "org-wide team: packages write on every repository"}]


def _external_problem(config: dict, repo_org: str, repo_name: str) -> str:
    """Why an external-oidc spec cannot be evaluated; empty when it is complete. Never guesses a missing field."""
    if config["preset"] not in PRESETS:
        return f"unknown preset {config['preset']!r}"
    if config["delivery"] not in DELIVERY:
        return f"unknown delivery {config['delivery']!r}"
    if not config["issuer"]:
        return "spec.oidc.issuer is missing"
    if not repo_org or not repo_name:
        return "repoOrg and repoName must name the GitLab project"
    return ""


def _audience_details(status: dict) -> dict:
    """What the reconciler recorded in status.audiences, for display: per slot the value, when and why it was minted,
    the integration inputs it was minted for, and the audiences still accepted until retireAfter."""
    audiences = status.get("audiences") or {}
    slots = []
    for key, label in (("write", "Write"), ("read", "Read")):
        slot = audiences.get(key) or {}
        if not slot.get("value"):
            continue
        slots.append({"key": key, "label": label, "value": slot["value"], "since": slot.get("since", ""),
                      "source": slot.get("source", ""), "inputs": slot.get("inputs") or {}})
    previous = []
    for key in ("write", "read"):
        old = (audiences.get("previous") or {}).get(key) or {}
        if old.get("value"):
            previous.append({"key": key, "value": old["value"], "retire_after": old.get("retireAfter", "")})
    delivery = status.get("delivery") or {}
    return {"recorded": bool(slots), "slots": slots, "previous": previous,
            "delivery_checked": delivery.get("checkedAt", ""),
            "delivery_repos": [{"repo": r.get("repo", ""), "state": r.get("state", ""), "changed": r.get("changed") or []}
                               for r in delivery.get("repos") or []]}


def _repo_keys(spec: dict) -> set:
    names = spec.get("repoNames") or ([spec["repoName"]] if spec.get("repoName") else [])
    return {f"{spec.get('repoOrg', '')}/{n}".lower() for n in names}


def repo_conflicts(binding: dict) -> list[dict]:
    """Other integrations that write the SAME GitHub Actions variables to a repository this one writes to. A repo has
    one FORGEJO_OIDC_AUDIENCE variable, so two integrations with configureGithub on the same repo overwrite each other."""
    items, _error = _read_items()
    mine = next((cr for cr in items if (cr.get("metadata") or {}).get("name") == binding["name"]), None)
    if not mine or not (mine.get("spec") or {}).get("configureGithub"):
        return []
    mine_repos = _repo_keys(mine.get("spec") or {})
    found = []
    for cr in items:
        spec, name = cr.get("spec") or {}, (cr.get("metadata") or {}).get("name", "")
        if name == binding["name"] or not spec.get("configureGithub") or spec.get("authStrategy") != "github-oidc":
            continue
        shared = sorted(mine_repos & _repo_keys(spec))
        if shared:
            found.append({"name": name, "repos": shared})
    return found


def _binding(cr: dict) -> dict | None:
    spec, status, meta = cr.get("spec") or {}, cr.get("status") or {}, cr.get("metadata") or {}
    strategy = spec.get("authStrategy", "")
    external = strategy == EXTERNAL
    if strategy not in STRATEGIES and not external:
        return None
    name = meta.get("name", "")
    repo_org = spec.get("repoOrg", "")
    repo_name = spec.get("repoName", "")
    # external-oidc names ONE project: repoNames is never read for it (the contract forbids several).
    repo_names = [] if external else list(spec.get("repoNames") or [])
    repos = [repo_name] if repo_name else repo_names
    config = external_config(spec) if external else {}
    rules = claim_rules(strategy, repo_org, repo_name, repo_names, config or None)
    # The claim side of an external binding is always one project, so it is never org-wide or a wildcard.
    org_wide = not repos and not external
    wildcard = org_wide or len(repos) > 1
    if org_wide:
        reason = (f"Org-wide: every repository under {repo_org} can assume this identity, including repositories "
                  "created later.")
    elif len(repos) > 1:
        reason = (f"{len(repos)} repositories share one identity: a compromised workflow in any of them can act as "
                  "all the others.")
    else:
        reason = ""
    # Forgejo side of external-oidc: repoOrg is the GitLab group. The reconciler creates one team per project in
    # spec.org (name from external_team_name) and attaches the Forgejo repo <spec.org>/<repoName> to it.
    if external:
        level = spec.get("accessLevel") or "write"
        targets = [{"org": spec.get("org", ""), "team": external_team_name(level, repo_org, repo_name), "access": level,
                    "repo": repo_name, "note": ""}]
    else:
        targets = _targets(spec, repos)
    if external:
        info = {"issuer": config["issuer"], "provider": PRESETS.get(config["preset"], {}).get("provider", "gitlab"),
                "label": PRESETS.get(config["preset"], {}).get("label", config["preset"])}
    else:
        info = STRATEGIES[strategy]
    annotations = meta.get("annotations") or {}
    deleting = annotations.get(ciintegrations.DELETE_ANNOTATION) == "true"
    target_label = (f"Forgejo \u00b7 {targets[0]['org']}/{targets[0]['team']}" if len(targets) == 1
                    else f"Forgejo \u00b7 {len(targets)} teams ({targets[0]['access']})")
    problem = _external_problem(config, repo_org, repo_name) if external else ""
    project = f"{repo_org}/{repo_name}" if external else ""
    return {
        "id": name, "name": name, "namespace": meta.get("namespace", ""), "mode": "Job",
        "strategy": strategy, "provider": info["provider"],
        "issuer": info["issuer"], "issuer_label": info["label"],
        "rules": rules, "subject": "; ".join(rule_text(r) for r in rules),
        "subject_claim": rules[0]["claim"] if rules else "",
        "repos": repos, "repo_org": repo_org, "org": spec.get("org", ""), "org_wide": org_wide,
        "forgejo_org": spec.get("org", "") if external else repo_org,
        "wildcard": wildcard, "wildcard_reason": reason,
        "external": external, "project": project, "preset": config.get("preset", ""),
        "delivery": config.get("delivery", ""),
        "delivery_sentence": DELIVERY.get(config.get("delivery", ""), {}).get("sentence", ""),
        "require_protected": config.get("require_protected", False), "ref_patterns": config.get("ref_patterns", []),
        "issuer_allowed": issuer_allowed(info["issuer"]) if external else True, "config_error": problem,
        "audience": status.get("audience", ""), "read_audience": "" if spec.get("skipReadAccess") else status.get("readAudience", ""),
        "audience_details": _audience_details(status), "configure_github": bool(spec.get("configureGithub")),
        "scope": spec.get("scope") or DEFAULT_SCOPE, "skip_read": bool(spec.get("skipReadAccess")),
        "target_kind": "Forgejo", "targets": targets, "target": target_label,
        "bot": spec.get("forgejoUsername", ""), "access_level": spec.get("accessLevel") or "write",
        "phase": status.get("phase", ""), "state": "Deleting" if deleting else (status.get("phase") or "Pending"),
        "deleting": deleting, "message": status.get("message", ""), "last_reconcile": status.get("lastReconcileTime", ""),
        "created": meta.get("creationTimestamp", ""),
        "url": f"/manage/identity?binding={name}",
    }


def list_bindings() -> tuple[list[dict], str]:
    """Every OIDC CIIntegration as a binding, sorted by name, plus an error string when the cluster is unreadable."""
    items, error = _read_items()
    bindings = [b for b in (_binding(cr) for cr in items) if b]
    return sorted(bindings, key=lambda b: b["name"]), error


def get_binding(name: str) -> dict | None:
    for binding in list_bindings()[0]:
        if binding["name"] == name:
            return binding
    return None


def bindings_for_integration(name: str) -> list[dict]:
    """The binding(s) of one CIIntegration: one for an OIDC strategy, none for client-secret / signed-jwt (those
    use a Keycloak client, not claim matching) or when the integration cannot be read."""
    try:
        cr = ciintegrations.get_ciintegration(CR_NAMESPACE, name)
    except Exception:  # noqa: BLE001 - callers render a section; absence reads as "no binding"
        return []
    binding = _binding(cr) if cr else None
    return [binding] if binding else []


def nav_count() -> int | None:
    """Sidebar badge: the number of bindings, None when the cluster is unreadable or there are none."""
    bindings, error = list_bindings()
    return None if error or not bindings else len(bindings)


nav_counts.register_provider("identity", nav_count)


def filter_bindings(bindings: list[dict], mode: str) -> list[dict]:
    """Mode filter: every real binding is Job mode, so Pod is always empty."""
    return [b for b in bindings if mode in ("", "all") or b["mode"].lower() == mode]


# -- access matrix ---------------------------------------------------------------------------------------------


def access_matrix(bindings: list[dict]) -> dict:
    """Projection of the bindings: rows are repositories (org-wide bindings give an ``org/*`` row), columns are
    Forgejo teams, a cell lists who grants that access."""
    columns: list[str] = []
    rows: dict[str, dict] = {}
    for binding in bindings:
        for target in binding["targets"]:
            column = f"{target['org']}/{target['team']}"
            if column not in columns:
                columns.append(column)
            repo = f"{binding['forgejo_org']}/{target['repo']}"
            row = rows.setdefault(repo, {"repo": repo, "wildcard": target["repo"] == "*", "cells": {}})
            row["cells"].setdefault(column, []).append({"access": target["access"], "binding": binding["name"]})
    return {"columns": sorted(columns), "rows": [rows[k] for k in sorted(rows)]}


# -- cluster trust ---------------------------------------------------------------------------------------------


def issuers_in_use(bindings: list[dict]) -> list[dict]:
    seen: dict[str, dict] = {}
    for binding in bindings:
        entry = seen.setdefault(binding["issuer"], {"issuer": binding["issuer"], "label": binding["issuer_label"],
                                                    "audiences": [], "bindings": []})
        for audience in (binding["audience"], binding["read_audience"]):
            if audience and audience not in entry["audiences"]:
                entry["audiences"].append(audience)
        entry["bindings"].append(binding["name"])
    return [seen[k] for k in sorted(seen)]


def _q(value: str) -> str:
    return json.dumps(value)  # a JSON string is a valid YAML double-quoted scalar


def _cel(value: str) -> str:
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def authentication_configuration(bindings: list[dict]) -> str:
    """A generated Kubernetes AuthenticationConfiguration for the issuers in use. PREVIEW ONLY: nothing reads or
    applies it. An API server accepts only https issuer URLs, so the Forgejo Actions issuer (a urn) is left as a
    comment. One entry per issuer (the API server requires unique issuer URLs), validation is the union of the
    bindings' repositories, which is what a single authenticator per issuer can express."""
    lines = []
    entries = 0
    for entry in issuers_in_use(bindings):
        if not entry["issuer"].startswith("https://"):
            lines.append(f"# {entry['issuer']} is not an https URL: a Kubernetes API server cannot use it as a JWT issuer.")
            continue
        members = [b for b in bindings if b["issuer"] == entry["issuer"]]
        if members[0]["external"]:
            # An external CI issuer has no "repository" claim: the project is project_path. ref_protected and ref
            # rules are enforced by Forgejo's Authorized Integration only; this preview does not repeat them.
            projects = sorted({b["project"] for b in members if b["project"]})
            checks = ["claims.project_path in [" + ", ".join(_cel(p) for p in projects) + "]"] if projects else []
            claim, prefix, what = "project_path", "gl:", "project"
            lines.append("# ref_protected and ref rules are enforced by Forgejo only and are not part of this preview.")
        else:
            repos = sorted({f"{b['repo_org']}/{r}" for b in members for r in b["repos"]})
            owners = sorted({b["repo_org"] for b in members if b["org_wide"]})
            checks = []
            if repos:
                checks.append("claims.repository in [" + ", ".join(_cel(r) for r in repos) + "]")
            if owners:
                checks.append("claims.repository_owner in [" + ", ".join(_cel(o) for o in owners) + "]")
            claim, prefix, what = "repository", "gh:", "repository"
        lines += ["- issuer:", f"    url: {_q(entry['issuer'])}", "    audiences:"]
        lines += [f"    - {_q(a)}" for a in entry["audiences"]] or ["    # no audience yet: bindings not reconciled"]
        lines += ["  claimMappings:", "    username:", f"      expression: {_q(chr(39) + prefix + chr(39) + ' + claims.' + claim)}"]
        lines += ["  claimValidationRules:", f"  - expression: {_q(' || '.join(checks) or 'false')}",
                  f'    message: "{what} is not covered by a binding"']
        entries += 1
    head = ["apiVersion: apiserver.config.k8s.io/v1beta1", "kind: AuthenticationConfiguration",
            "jwt:" if entries else "jwt: []"]
    return "\n".join(head + lines) + "\n"


# -- test & use: a pure evaluation -----------------------------------------------------------------------------


def sample_claims(binding: dict) -> dict:
    """A token that the binding's own rules accept, as the starting point of the Test & use form."""
    if binding["external"]:
        preset = PRESETS.get(binding["preset"]) or PRESETS[DEFAULT_PRESET]
        ref = binding["ref_patterns"][0].replace("*", "x") if binding["ref_patterns"] else preset["sample"]["ref"]
        return {"iss": binding["issuer"], "aud": binding["audience"], preset["project_claim"]: binding["project"],
                preset["protected_claim"]: preset["protected_value"], preset["ref_claim"]: ref, **{
                    k: v for k, v in preset["sample"].items() if k != preset["ref_claim"]}}
    org = binding["repo_org"] or "org"
    repo = binding["repos"][0] if binding["repos"] else "example-repo"
    return {"iss": binding["issuer"], "aud": binding["audience"], "repository": f"{org}/{repo}",
            "repository_owner": org, "sub": f"repo:{org}/{repo}:ref:{SAMPLE_REF}",
            "runner_environment": "github-hosted", "event_name": "push", "fork": False}


def claims_from_query(binding: dict, query: dict) -> dict:
    claims = sample_claims(binding)
    if not query.get("run"):
        return claims
    if binding["external"]:
        preset = PRESETS.get(binding["preset"]) or PRESETS[DEFAULT_PRESET]
        for key in ("iss", "aud", preset["project_claim"], preset["protected_claim"], preset["ref_claim"],
                    *preset["not_enforced"]):
            claims[key] = (query.get(key) or "").strip()[:300]
        return claims
    for key in ("iss", "aud", "repository", "repository_owner", "sub", "runner_environment", "event_name"):
        claims[key] = (query.get(key) or "").strip()[:300]
    claims["fork"] = query.get("fork") == "1"
    return claims


def evaluate(binding: dict, claims: dict) -> dict:
    """Would Forgejo accept this token for this binding? Reproduces the checks that exist, nothing more: the issuer,
    the audience (write or read companion) and every claim rule. runner_environment and fork pull requests are
    reported as NOT enforced; they never change the verdict. For external-oidc the rules are the preset's, and the
    claims the preset lists as not enforced are shown the same way."""
    checks = []

    def check(claim, value, expected, passed, detail):
        checks.append({"claim": claim, "value": value, "expected": expected, "state": "pass" if passed else "fail",
                       "enforced": True, "detail": detail})

    def not_enforced(claim, value, detail):
        checks.append({"claim": claim, "value": value, "expected": "", "state": "not-enforced", "enforced": False,
                       "detail": detail})

    iss = claims.get("iss", "")
    issuer_ok = bool(binding["issuer"]) and iss == binding["issuer"]
    check("iss", iss, binding["issuer"], issuer_ok,
          "trusted issuer" if issuer_ok else f"this binding only trusts {binding['issuer'] or 'no issuer (not configured)'}")

    aud = claims.get("aud", "")
    scope = None
    if aud and aud == binding["audience"]:
        scope = binding["scope"]
    elif aud and binding["read_audience"] and aud == binding["read_audience"]:
        scope = "read:package"
    if not binding["audience"]:
        check("aud", aud, "", False, "no audience yet: the reconciler has not created the Authorized Integration")
    else:
        check("aud", aud, binding["audience"], scope is not None,
              f"matches, grants {scope}" if scope else "does not match the audience the job requests")

    rules_ok = True
    for rule in binding["rules"]:
        passed = rule_matches(rule, claims)
        rules_ok = rules_ok and passed
        check(rule["claim"], claims.get(rule["claim"], ""), rule_text(rule), passed,
              "matches the claim rule" if passed else "no match for the claim rule")

    config_ok = not binding["config_error"]
    if not config_ok:
        check("binding", "", "a complete spec", False, binding["config_error"])

    if binding["external"]:
        preset = PRESETS.get(binding["preset"]) or PRESETS[DEFAULT_PRESET]
        if not binding["require_protected"]:
            not_enforced(preset["protected_claim"], claims.get(preset["protected_claim"], ""),
                         "not enforced: requireProtectedRef is off, protected and unprotected refs both pass")
        if not binding["ref_patterns"]:
            not_enforced(preset["ref_claim"], claims.get(preset["ref_claim"], ""),
                         "not enforced: no refPatterns, any ref passes")
        for claim in preset["not_enforced"]:
            not_enforced(claim, claims.get(claim, ""), "not enforced: no rule looks at this claim")
    else:
        for claim in ("runner_environment", "event_name"):
            not_enforced(claim, claims.get(claim, ""), "not enforced: no rule looks at this claim")
        if claims.get("fork"):
            not_enforced("fork pull request", "yes", "not enforced: a fork pull request is not rejected by any rule")

    accepted = bool(checks[0]["state"] == "pass" and scope and rules_ok and config_ok)
    failed = [c["claim"] for c in checks if c["enforced"] and c["state"] == "fail"]
    return {"accepted": accepted, "scope": scope if accepted else None, "checks": checks,
            "verdict": (f"Accepted: Forgejo would issue a {scope} token for {binding['bot'] or 'the bot'}."
                        if accepted else "Rejected: " + ", ".join(failed))}


def registry_host() -> str:
    return HOMEPAGE_URL.replace("https://", "").replace("http://", "").rstrip("/") or "<forgejo-host>"


def workflow_snippet(binding: dict) -> str:
    """The token request a job of this binding runs. For the Forgejo registry; built on the same ambient
    ACTIONS_ID_TOKEN_REQUEST_* variables the Test workflow of the integration uses."""
    host = registry_host()
    audience = binding["audience"] or "<audience: available after the first reconcile>"
    return (
        "permissions:\n  id-token: write\n  contents: read\n"
        "steps:\n  - name: Request token\n    id: idtoken\n    run: |\n"
        '      TOKEN=$(curl -sH "Authorization: bearer $ACTIONS_ID_TOKEN_REQUEST_TOKEN" \\\n'
        f'        "$ACTIONS_ID_TOKEN_REQUEST_URL&audience={audience}" | jq -r .value)\n'
        '      echo "::add-mask::$TOKEN"\n      echo "token=$TOKEN" >> "$GITHUB_OUTPUT"\n'
        "  - name: Log in to the Forgejo registry\n    run: |\n"
        f'      echo "${{{{ steps.idtoken.outputs.token }}}}" | docker login {host} -u {binding["bot"] or "x"} --password-stdin\n'
    )


# -- handover sheet (external-oidc) ------------------------------------------------------------------------------
# Rendered by Test and use and by the CLI `publishers guide`: the sentences are shared wording, keep them in step.

# Ported from ITL.Github/actions/forgejo-oidc-login/login.py: token_endpoint (the /v2/ challenge realm), verify (the
# token endpoint call with Basic x:<token>, 401/403 is fatal, anything else only warns) and write_auth (the docker
# config entry written directly, no `docker login` credential warning). fetch_token is NOT ported: GitLab already
# puts the token in the job environment (the id_tokens variable), there is no request URL to call.
EXCHANGE_PY = """\
import base64, json, os, re, sys, urllib.error, urllib.parse, urllib.request
registry = "__REGISTRY__"
token = os.environ["FORGEJO_ID_TOKEN"]
basic = "Basic " + base64.b64encode(("x:" + token).encode()).decode()
try:
    urllib.request.urlopen("https://" + registry + "/v2/", timeout=30)
    challenge = ""
except urllib.error.HTTPError as error:
    challenge = error.headers.get("WWW-Authenticate", "")
realm = re.search(r'realm="([^"]+)"', challenge)
service = re.search(r'service="([^"]+)"', challenge)
if realm:
    url = realm.group(1) + ("?service=" + urllib.parse.quote(service.group(1)) if service else "")
    try:
        urllib.request.urlopen(urllib.request.Request(url, headers={"Authorization": basic}), timeout=30).read()
    except urllib.error.HTTPError as error:
        if error.code in (401, 403):
            sys.exit(registry + " rejected the OIDC token (HTTP " + str(error.code) + "): check the audience and the claims")
        print("warning: could not verify the login (HTTP " + str(error.code) + "); continuing")
    except Exception as error:
        print("warning: could not verify the login: " + str(error) + "; continuing")
config_dir = os.environ.get("DOCKER_CONFIG") or os.path.expanduser("~/.docker")
os.makedirs(config_dir, exist_ok=True)
path = os.path.join(config_dir, "config.json")
try:
    config = json.load(open(path))
except Exception:
    config = {}
config.setdefault("auths", {})[registry] = {"auth": base64.b64encode(("x:" + token).encode()).decode()}
open(path, "w").write(json.dumps(config, indent=2))
os.chmod(path, 0o600)
print("Logged in to " + registry)
"""


def gitlab_job_snippet(binding: dict) -> str:
    """Copy-paste GitLab job: the id_tokens request (aud is the Forgejo audience, a configuration value, not a
    secret) and the exchange step. NOT yet tested against a GitLab runner."""
    audience = binding["audience"] or "<audience: available after the first reconcile>"
    body = EXCHANGE_PY.replace("__REGISTRY__", registry_host()).rstrip("\n").split("\n")
    lines = [
        "# Exchange step ported from ITL.Github/actions/forgejo-oidc-login/login.py (token_endpoint, verify, write_auth).",
        "# NOT yet tested against a GitLab runner. Needs python3 on the runner and HTTPS access to the registry.",
        "publish:", "  id_tokens:", "    FORGEJO_ID_TOKEN:", f"      aud: {audience}",
        "  script:", "    - |", "      python3 - <<'PY'", *[f"      {line}" for line in body], "      PY",
    ]
    return "\n".join(lines) + "\n"


def claim_sentences(binding: dict) -> list[str]:
    """The required claims in plain words."""
    preset = PRESETS.get(binding["preset"]) or PRESETS[DEFAULT_PRESET]
    out = [f"{preset['project_claim']} must be exactly {binding['project']}"]
    if binding["require_protected"]:
        out.append(f"{preset['protected_claim']} must be {preset['protected_value']} (the job runs on a protected "
                   "branch or tag)")
    else:
        out.append(f"{preset['protected_claim']} is not required (requireProtectedRef is off): unprotected refs pass")
    if binding["ref_patterns"]:
        out.append(f"{preset['ref_claim']} must match one of: " + ", ".join(binding["ref_patterns"]))
    else:
        out.append(f"{preset['ref_claim']} can be any ref (no refPatterns)")
    return out


def handover(binding: dict) -> dict:
    """Everything the external party needs, with no secret in it: the audience is a configuration value."""
    target = binding["targets"][0] if binding["targets"] else {"org": "", "team": ""}
    return {
        "registry": registry_host(), "audience": binding["audience"] or "pending first reconcile",
        "issuer": binding["issuer"], "claims": claim_sentences(binding),
        "delivery": binding["delivery"], "delivery_sentence": binding["delivery_sentence"],
        "access": f"{binding['access_level']} access, Forgejo team {target['org']}/{target['team']}",
        "snippet": gitlab_job_snippet(binding),
        "notes": ("The exchange step is ported from the GitHub flow and is NOT yet tested against a GitLab runner. "
                  "Forgejo must reach the issuer's /.well-known/openid-configuration and its jwks_uri over HTTPS."),
    }


# -- activity --------------------------------------------------------------------------------------------------


def binding_audit(name: str, limit: int = 20) -> list[dict]:
    """Portal audit entries about this binding (newest first). The target is the name, optionally followed by ':'
    or a space and detail; no other match is attempted."""
    found = [e for e in audit.read_audit() if isinstance(e, dict)
             and (e.get("target") == name or str(e.get("target", "")).startswith((name + ":", name + " ")))]
    return found[:limit]


# -- create ----------------------------------------------------------------------------------------------------

_create_lock = threading.Lock()


def build_manifest(name: str, strategy: str, repo_org: str, scope_kind: str, repos: list, access: str,
                   team: str, *, forgejo_org: str = "", oidc: dict | None = None) -> dict:
    """A CIIntegration shaped like ciintegrations.create_ciintegration builds it, extended with the OIDC strategy,
    access level and repo scope. Applied in ONE call (not create-then-patch) so the reconciler can never see the
    resource with a different default strategy in between."""
    external = strategy == EXTERNAL
    spec = {
        "clientId": name, "forgejoUsername": f"{name}-bot", "org": forgejo_org if external else repo_org,
        "teamName": team or DEFAULT_TEAM_NAME,
        "scope": DEFAULT_SCOPE, "repoProvider": PRESETS[DEFAULT_PRESET]["provider"] if external else STRATEGIES[strategy]["provider"],
        "repoOrg": repo_org, "authStrategy": strategy, "accessLevel": access,
    }
    if external:
        spec["oidc"] = oidc
    if scope_kind == "single":
        spec["repoName"] = repos[0]
    elif scope_kind == "several":
        spec["repoNames"] = repos
    if DEFAULT_CONFIGURE_GITHUB and strategy == "github-oidc":
        spec["configureGithub"] = True
    return {"apiVersion": "ci.itl.io/v1alpha1", "kind": "CIIntegration",
            "metadata": {"name": name, "namespace": CR_NAMESPACE}, "spec": spec}


def validate_issuer(issuer: str) -> str:
    """An error string, empty when the issuer is acceptable: https only, no userinfo, query or fragment, at most 256
    characters, and on the operator allow-list (empty list: nothing is acceptable)."""
    issuer = issuer.strip()
    parts = urlsplit(issuer)
    if (parts.scheme != "https" or not parts.hostname or parts.username is not None or parts.password is not None
            or "?" in issuer or "#" in issuer or len(issuer) > 256 or re.search(r"\s", issuer)):
        return "the issuer must be an https URL without credentials, query or fragment (at most 256 characters)."
    if not issuer_allowed(issuer):
        return f"{ISSUER_NOT_ALLOWED}."
    return ""


def _validate_external(form: dict) -> tuple[dict | None, str]:
    issuer = form.get("issuer", "").strip()
    error = validate_issuer(issuer)
    if error:
        return None, error
    org = form.get("org", "").strip()
    if org not in ALLOWED_ORGS:
        return None, f"{org!r} is not in allowedOrgs {sorted(ALLOWED_ORGS)}."
    segments = [s for s in form.get("project", "").strip().strip("/").split("/")]
    if (len(segments) < 2 or len(segments) > 10 or any(s in (".", "..") or not PROJECT_SEGMENT_RE.match(s) for s in segments)
            or len("/".join(segments)) > 200):
        return None, "the project must be the GitLab path group/project (nested groups allowed), for example acme/payments-lib."
    repo_org, repo_name = "/".join(segments[:-1]), segments[-1]
    patterns = [p for p in re.split(r"[,\s]+", form.get("ref_patterns", "")) if p]
    if len(patterns) > MAX_REF_PATTERNS or any(not REF_PATTERN_RE.match(p) for p in patterns):
        return None, (f"ref patterns: at most {MAX_REF_PATTERNS}, each up to 128 characters of letters, digits and "
                      "._/*- (only * is a wildcard).")
    access = form.get("access", "write")
    if access not in ("read", "write"):
        return None, "access must be read or write."
    name = form.get("name", "").strip().lower() or f"{ciintegrations.slugify(repo_name)}-ci"
    if not NAME_RE.match(name):
        return None, "the binding name must be lowercase letters, digits and dashes (it becomes the resource name)."
    team = form.get("team", "").strip()
    if team and not re.match(r"^[A-Za-z0-9._-]{1,60}$", team):
        return None, "invalid team name."
    # Unprotected refs are an explicit opt-out: an absent field means the safe default (protected refs only).
    oidc = {"issuer": issuer, "preset": DEFAULT_PRESET, "delivery": DEFAULT_DELIVERY,
            "requireProtectedRef": form.get("allow_unprotected") != "1"}
    if patterns:
        oidc["refPatterns"] = patterns
    return {"name": name, "strategy": EXTERNAL, "org": org, "scope_kind": "single", "repos": [repo_name],
            "access": access, "team": team, "repo_org": repo_org, "oidc": oidc,
            "forgejo_team": external_team_name(access, repo_org, repo_name)}, ""


def validate_new(form: dict) -> tuple[dict | None, str]:
    """(clean values, error). Every field is checked here; the route only reports the error."""
    strategy = form.get("strategy", "github-oidc")
    if strategy == EXTERNAL:
        return _validate_external(form)
    if strategy not in STRATEGIES:
        return None, f"unknown issuer {strategy!r}."
    org = form.get("org", "").strip()
    if org not in ALLOWED_ORGS:
        return None, f"{org!r} is not in allowedOrgs {sorted(ALLOWED_ORGS)}."
    scope_kind = form.get("scope_kind", "single")
    if scope_kind not in SCOPE_KINDS:
        return None, "pick single repository, several repositories or whole organisation."
    repos = [r.strip() for r in re.split(r"[,\s]+", form.get("repos", "")) if r.strip()]
    if scope_kind == "single" and len(repos) != 1:
        return None, "single repository scope needs exactly one repository name."
    if scope_kind == "several" and len(repos) < 2:
        return None, "several repositories scope needs at least two names."
    if scope_kind == "org":
        repos = []
    bad = [r for r in repos if not REPO_RE.match(r)]
    if bad:
        return None, f"invalid repository name {bad[0]!r}."
    access = form.get("access", "write")
    if access not in ("read", "write"):
        return None, "access must be read or write."
    name = form.get("name", "").strip().lower()
    if not name and scope_kind == "single":
        name = f"{ciintegrations.slugify(repos[0])}-ci"
    if not NAME_RE.match(name):
        return None, "the binding name must be lowercase letters, digits and dashes (it becomes the resource name)."
    team = form.get("team", "").strip()
    if team and not re.match(r"^[A-Za-z0-9._-]{1,60}$", team):
        return None, "invalid team name."
    if scope_kind != "single" and form.get("wildcard_ack") != "1":
        return None, "a wildcard binding needs the wildcard acknowledgement ticked."
    return {"name": name, "strategy": strategy, "org": org, "scope_kind": scope_kind, "repos": repos,
            "access": access, "team": team}, ""


def create_binding(values: dict, who: str) -> str:
    """Create one CIIntegration for a validated form. Returns a flash message; raises on cluster errors."""
    with _create_lock:
        if ciintegrations.ciintegration_exists(values["name"]):
            return f"{values['name']!r} already exists - nothing done."
        manifest = build_manifest(values["name"], values["strategy"], values.get("repo_org", values["org"]),
                                  values["scope_kind"], values["repos"], values["access"], values["team"],
                                  forgejo_org=values["org"], oidc=values.get("oidc"))
        kube.get_kube().apply_custom_object(kube.CI_GROUP, kube.CI_VERSION, kube.CI_PLURAL, CR_NAMESPACE,
                                            values["name"], manifest)
    scope = ", ".join(values["repos"]) if values["repos"] else f"{values['org']}/*"
    if values["strategy"] == EXTERNAL:
        scope = (f"{values['repo_org']}/{values['repos'][0]} on {values['oidc']['issuer']}, "
                 f"Forgejo team {values['org']}/{values['forgejo_team']}")
    audit.append_audit(who, "Created binding", f"{values['name']}: {values['strategy']} {scope} ({values['access']})")
    return (f"created binding {values['name']!r} ({values['strategy']}, {scope}). The reconciler creates the Forgejo "
            "Authorized Integration on its next scheduled pass, not instantly.")
