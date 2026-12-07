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

plus the issuer and the Forgejo-generated audience (status.audience; status.readAudience for the read:package
companion). repoName wins over repoNames, exactly like the reconciler. Nothing here is invented: no last-used data
exists, and runner_environment / fork pull requests are not enforced by any rule, so they are never evaluated.
"""

import json
import re
import threading

from base.config.settings import (
    ALLOWED_ORGS,
    CR_NAMESPACE,
    DEFAULT_CONFIGURE_GITHUB,
    DEFAULT_SCOPE,
    DEFAULT_TEAM_NAME,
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


def claim_rules(strategy: str, repo_org: str, repo_name: str, repo_names: list) -> list[dict]:
    """The Authorized Integration claim rules the reconciler creates for this spec. ``kind`` is eq, in, glob or
    glob_in; ``values`` is the list the claim is matched against."""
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


# -- bindings --------------------------------------------------------------------------------------------------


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


def _binding(cr: dict) -> dict | None:
    spec, status, meta = cr.get("spec") or {}, cr.get("status") or {}, cr.get("metadata") or {}
    strategy = spec.get("authStrategy", "")
    if strategy not in STRATEGIES:
        return None
    name = meta.get("name", "")
    repo_org = spec.get("repoOrg", "")
    repo_name = spec.get("repoName", "")
    repo_names = list(spec.get("repoNames") or [])
    repos = [repo_name] if repo_name else repo_names
    rules = claim_rules(strategy, repo_org, repo_name, repo_names)
    org_wide = not repos
    wildcard = org_wide or len(repos) > 1
    if org_wide:
        reason = (f"Org-wide: every repository under {repo_org} can assume this identity, including repositories "
                  "created later.")
    elif len(repos) > 1:
        reason = (f"{len(repos)} repositories share one identity: a compromised workflow in any of them can act as "
                  "all the others.")
    else:
        reason = ""
    targets = _targets(spec, repos)
    annotations = meta.get("annotations") or {}
    deleting = annotations.get(ciintegrations.DELETE_ANNOTATION) == "true"
    target_label = (f"Forgejo · {targets[0]['org']}/{targets[0]['team']}" if len(targets) == 1
                    else f"Forgejo · {len(targets)} teams ({targets[0]['access']})")
    return {
        "id": name, "name": name, "namespace": meta.get("namespace", ""), "mode": "Job",
        "strategy": strategy, "provider": STRATEGIES[strategy]["provider"],
        "issuer": STRATEGIES[strategy]["issuer"], "issuer_label": STRATEGIES[strategy]["label"],
        "rules": rules, "subject": "; ".join(rule_text(r) for r in rules), "subject_claim": rules[0]["claim"],
        "repos": repos, "repo_org": repo_org, "org": spec.get("org", ""), "org_wide": org_wide,
        "wildcard": wildcard, "wildcard_reason": reason,
        "audience": status.get("audience", ""), "read_audience": "" if spec.get("skipReadAccess") else status.get("readAudience", ""),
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
            repo = f"{binding['repo_org']}/{target['repo']}"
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
        repos = sorted({f"{b['repo_org']}/{r}" for b in members for r in b["repos"]})
        owners = sorted({b["repo_org"] for b in members if b["org_wide"]})
        checks = []
        if repos:
            checks.append("claims.repository in [" + ", ".join(_cel(r) for r in repos) + "]")
        if owners:
            checks.append("claims.repository_owner in [" + ", ".join(_cel(o) for o in owners) + "]")
        lines += ["- issuer:", f"    url: {_q(entry['issuer'])}", "    audiences:"]
        lines += [f"    - {_q(a)}" for a in entry["audiences"]] or ["    # no audience yet: bindings not reconciled"]
        lines += ["  claimMappings:", "    username:", f"      expression: {_q(chr(39) + 'gh:' + chr(39) + ' + claims.repository')}"]
        lines += ["  claimValidationRules:", f"  - expression: {_q(' || '.join(checks) or 'false')}",
                  '    message: "repository is not covered by a binding"']
        entries += 1
    head = ["apiVersion: apiserver.config.k8s.io/v1beta1", "kind: AuthenticationConfiguration",
            "jwt:" if entries else "jwt: []"]
    return "\n".join(head + lines) + "\n"


# -- test & use: a pure evaluation -----------------------------------------------------------------------------


def sample_claims(binding: dict) -> dict:
    """A token that the binding's own rules accept, as the starting point of the Test & use form."""
    org = binding["repo_org"] or "org"
    repo = binding["repos"][0] if binding["repos"] else "example-repo"
    return {"iss": binding["issuer"], "aud": binding["audience"], "repository": f"{org}/{repo}",
            "repository_owner": org, "sub": f"repo:{org}/{repo}:ref:{SAMPLE_REF}",
            "runner_environment": "github-hosted", "event_name": "push", "fork": False}


def claims_from_query(binding: dict, query: dict) -> dict:
    claims = sample_claims(binding)
    if not query.get("run"):
        return claims
    for key in ("iss", "aud", "repository", "repository_owner", "sub", "runner_environment", "event_name"):
        claims[key] = (query.get(key) or "").strip()[:300]
    claims["fork"] = query.get("fork") == "1"
    return claims


def evaluate(binding: dict, claims: dict) -> dict:
    """Would Forgejo accept this token for this binding? Reproduces the checks that exist, nothing more: the issuer,
    the audience (write or read companion) and every claim rule. runner_environment and fork pull requests are
    reported as NOT enforced; they never change the verdict."""
    checks = []

    def check(claim, value, expected, passed, detail):
        checks.append({"claim": claim, "value": value, "expected": expected, "state": "pass" if passed else "fail",
                       "enforced": True, "detail": detail})

    iss = claims.get("iss", "")
    check("iss", iss, binding["issuer"], iss == binding["issuer"],
          "trusted issuer" if iss == binding["issuer"] else f"this binding only trusts {binding['issuer']}")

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

    for claim in ("runner_environment", "event_name"):
        checks.append({"claim": claim, "value": claims.get(claim, ""), "expected": "", "state": "not-enforced",
                       "enforced": False, "detail": "not enforced: no rule looks at this claim"})
    if claims.get("fork"):
        checks.append({"claim": "fork pull request", "value": "yes", "expected": "", "state": "not-enforced",
                       "enforced": False, "detail": "not enforced: a fork pull request is not rejected by any rule"})

    accepted = bool(checks[0]["state"] == "pass" and scope and rules_ok)
    failed = [c["claim"] for c in checks if c["enforced"] and c["state"] == "fail"]
    return {"accepted": accepted, "scope": scope if accepted else None, "checks": checks,
            "verdict": (f"Accepted: Forgejo would issue a {scope} token for {binding['bot'] or 'the bot'}."
                        if accepted else "Rejected: " + ", ".join(failed))}


def workflow_snippet(binding: dict) -> str:
    """The token request a job of this binding runs. For the Forgejo registry; built on the same ambient
    ACTIONS_ID_TOKEN_REQUEST_* variables the Test workflow of the integration uses."""
    host = HOMEPAGE_URL.replace("https://", "").replace("http://", "").rstrip("/") or "<forgejo-host>"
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
                   team: str) -> dict:
    """A CIIntegration shaped like ciintegrations.create_ciintegration builds it, extended with the OIDC strategy,
    access level and repo scope. Applied in ONE call (not create-then-patch) so the reconciler can never see the
    resource with a different default strategy in between."""
    spec = {
        "clientId": name, "forgejoUsername": f"{name}-bot", "org": repo_org, "teamName": team or DEFAULT_TEAM_NAME,
        "scope": DEFAULT_SCOPE, "repoProvider": STRATEGIES[strategy]["provider"], "repoOrg": repo_org,
        "authStrategy": strategy, "accessLevel": access,
    }
    if scope_kind == "single":
        spec["repoName"] = repos[0]
    elif scope_kind == "several":
        spec["repoNames"] = repos
    if DEFAULT_CONFIGURE_GITHUB and strategy == "github-oidc":
        spec["configureGithub"] = True
    return {"apiVersion": "ci.itl.io/v1alpha1", "kind": "CIIntegration",
            "metadata": {"name": name, "namespace": CR_NAMESPACE}, "spec": spec}


def validate_new(form: dict) -> tuple[dict | None, str]:
    """(clean values, error). Every field is checked here; the route only reports the error."""
    strategy = form.get("strategy", "github-oidc")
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
        manifest = build_manifest(values["name"], values["strategy"], values["org"], values["scope_kind"],
                                  values["repos"], values["access"], values["team"])
        kube.get_kube().apply_custom_object(kube.CI_GROUP, kube.CI_VERSION, kube.CI_PLURAL, CR_NAMESPACE,
                                            values["name"], manifest)
    scope = ", ".join(values["repos"]) if values["repos"] else f"{values['org']}/*"
    audit.append_audit(who, "Created binding", f"{values['name']}: {values['strategy']} {scope} ({values['access']})")
    return (f"created binding {values['name']!r} ({values['strategy']}, {scope}). The reconciler creates the Forgejo "
            "Authorized Integration on its next scheduled pass, not instantly.")
