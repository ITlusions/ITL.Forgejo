"""Cluster trust: the portal side of the round trip to the Talos API server configuration.

The portal only ever talks to Kubernetes. It reads what the applier CronJob last observed (a ConfigMap), previews the
GitHub issuer entry the bindings imply, and creates ClusterTrustRequest objects. A separate applier, the only holder of
Talos credentials, validates and applies them. Nothing here can reach a node.

Fail closed: anything unreadable is "unknown", never "applied" and never "in sync".
"""

import copy
import difflib
import json
import os
import re
from datetime import UTC, datetime

import yaml

from applier.merge import build_issuer_entry, canonical_json
from applier.merge import configuration_hash as canonical_hash
from applier.validate import ValidatedRequest
from base.config import settings
from base.services import kube

GROUP, VERSION, PLURAL, KIND = "ci.itl.io", "v1alpha1", "clustertrustrequests", "ClusterTrustRequest"
GITHUB_ISSUER = "https://token.actions.githubusercontent.com"
USERNAME_EXPRESSION = "'gh:' + claims.repository"

FRESH_SECONDS = 15 * 60
CLOCK_SKEW_SECONDS = 60
NAME_RE = re.compile(r"^ctr-[0-9]{14}-[0-9a-f]{8}$")
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+$")
MAX_LIST, MAX_AUDIENCE, MAX_REASON = 200, 256, 500
HISTORY_LIMIT = 10

PHASES = ("Pending", "Validating", "Planned", "Applying", "Applied", "Failed", "Rejected", "Cancelled", "RolledBack")
IN_FLIGHT = ("Pending", "Validating", "Applying")
TERMINAL = ("Applied", "Failed", "Rejected", "Cancelled", "RolledBack")

GATE_TEXT = {
    "disabled": "Cluster trust changes are switched off (CLUSTER_TRUST_ENABLED is not true).",
    "no-required-group": "No required group is configured (CLUSTER_TRUST_REQUIRED_GROUP is empty), so nobody may apply.",
    "no-groups": "No group membership reached the portal (the X-Auth-Request-Groups header is missing or empty).",
    "not-member": "You are not a member of the group that may apply cluster trust changes.",
}


# -- configuration (read at call time so a changed environment and tests both take effect) -------------------------


def _strip_group(value: str) -> str:
    value = value.strip()
    return value.removeprefix("/")


def trust_enabled() -> bool:
    return os.environ.get("CLUSTER_TRUST_ENABLED", "false").strip().lower() == "true"


def required_group() -> str:
    """The configured group with one leading slash dropped, like the header values. Empty means nobody."""
    return _strip_group(os.environ.get("CLUSTER_TRUST_REQUIRED_GROUP", ""))


def trust_namespace() -> str:
    return os.environ.get("CLUSTER_TRUST_NAMESPACE", "").strip() or settings.CR_NAMESPACE


def observed_configmap_name() -> str:
    """CLUSTER_TRUST_OBSERVED_CONFIGMAP when the chart sets it, else derived from the audit ConfigMap name
    (`<release>-ci-webhook-audit` -> `<release>-cluster-trust-observed`)."""
    explicit = os.environ.get("CLUSTER_TRUST_OBSERVED_CONFIGMAP", "").strip()
    if explicit:
        return explicit
    audit_name = os.environ.get("AUDIT_CONFIGMAP_NAME", "")
    suffix = "-ci-webhook-audit"
    return (audit_name.removesuffix(suffix)) + "-cluster-trust-observed"


def _now() -> datetime:
    return datetime.now(UTC)


# -- the group gate ----------------------------------------------------------------------------------------------


def gate(groups) -> tuple[bool, str]:
    """(allowed, code). Pure: groups is the already-normalised set from portal.current_groups(). Order matters:
    the feature switch first, then a misconfiguration (fail closed), then the caller's membership."""
    if not trust_enabled():
        return False, "disabled"
    wanted = required_group()
    if not wanted:
        return False, "no-required-group"
    if not groups:
        return False, "no-groups"
    if wanted not in groups:
        return False, "not-member"
    return True, ""


# -- canonical hashing and the observed state --------------------------------------------------------------------


# canonical_json and canonical_hash come from the applier: the observed ConfigMap hash is computed there, so the portal
# must hash exactly the same way or it would call every report "unknown" (and ensure_ascii differs by default).


def _unknown(reason: str) -> dict:
    return {"state": "unknown", "reason": reason, "document": "", "configuration": None, "hash": "", "observed_at": "",
            "age_seconds": None, "fresh": False, "mode": "", "nodes": []}


def _parse_nodes(raw: str) -> list:
    try:
        items = json.loads(raw) if raw.strip() else []
    except ValueError:
        return []
    return [{"name": str(n.get("name", ""))[:100], "ok": bool(n.get("ok")), "message": str(n.get("message", ""))[:300]}
            for n in items if isinstance(n, dict)] if isinstance(items, list) else []


def read_observed() -> dict:
    """What the applier last reported. state is "ok" or "unknown"; reason always says why. `fresh` needs the report to be
    at most FRESH_SECONDS old; applying is refused on a stale view because the live document may have moved."""
    name, namespace = observed_configmap_name(), trust_namespace()
    try:
        cm = kube.get_kube().get_configmap(namespace, name)
    except Exception as e:  # noqa: BLE001 - shown as unknown, never as an empty "no trust"
        return _unknown(f"the observed state ConfigMap {name!r} could not be read: {e.__class__.__name__}")
    if cm is None:
        return _unknown(f"the applier has not reported yet: ConfigMap {name!r} does not exist in {namespace!r} "
                        "(the applier CronJob is suspended, or has not completed a run)")
    data = cm.get("data") or {}
    missing = [k for k in ("document", "hash", "observedAt") if not str(data.get(k, "")).strip()]
    if missing:
        return _unknown(f"the observed state ConfigMap is incomplete: missing {', '.join(missing)}")
    try:
        observed_at = datetime.fromisoformat(data["observedAt"].strip())  # 3.11+ reads a trailing Z
        if observed_at.tzinfo is None:
            observed_at = observed_at.replace(tzinfo=UTC)
    except ValueError:
        return _unknown("the observed state ConfigMap has an unreadable observedAt timestamp")
    try:
        document = yaml.safe_load(data["document"])
    except yaml.YAMLError:
        return _unknown("the observed document is not valid YAML")
    configuration = document.get("configuration") if isinstance(document, dict) else None
    if not isinstance(configuration, dict) or not isinstance(configuration.get("jwt"), list) \
            or not all(isinstance(e, dict) for e in configuration["jwt"]):
        return _unknown("the observed document has no configuration.jwt list, so it is not a KubeAuthenticationConfig "
                        "this page understands")
    reported = data["hash"].strip()
    if canonical_hash(configuration) != reported:
        return _unknown("the reported hash does not match the reported document, so neither is trusted")
    age = int((_now() - observed_at).total_seconds())
    fresh = -CLOCK_SKEW_SECONDS <= age <= FRESH_SECONDS
    reason = "" if fresh else (f"the last report is {age // 60} minutes old (limit {FRESH_SECONDS // 60})"
                               if age > 0 else "the last report is dated in the future")
    return {"state": "ok", "reason": reason, "document": data["document"], "configuration": configuration, "hash": reported,
            "observed_at": observed_at.isoformat(timespec="seconds"), "age_seconds": age, "fresh": fresh,
            "mode": str(data.get("mode", ""))[:20], "nodes": _parse_nodes(data.get("nodes", ""))}


# -- the desired GitHub issuer entry and the diff ----------------------------------------------------------------


def github_bindings(bindings: list) -> list:
    """Bindings the cluster should trust: GitHub issuer, not being revoked."""
    return [b for b in bindings if b["issuer"] == GITHUB_ISSUER and not b.get("deleting")]


def desired_fields(bindings: list) -> dict:
    """audiences and repositories for the request, plus every reason the request cannot be expressed. The Kubernetes
    authenticator takes one list of audiences and the contract one list of repositories; an org-wide binding would
    need a repository_owner rule, which the contract cannot carry, so it blocks instead of silently widening."""
    members = github_bindings(bindings)
    # The audiences still accepted after a rotation (previous, until retireAfter) stay trusted too: a workflow that
    # still holds the old variable keeps working until the grace period ends, exactly as in Forgejo.
    audiences = sorted({a for b in members
                        for a in (b["audience"], b["read_audience"],
                                  *(p["value"] for p in b.get("audience_details", {}).get("previous", [])))
                        if a})
    repositories = sorted({f"{b['repo_org']}/{r}" for b in members for r in b["repos"]})
    problems = []
    org_wide = sorted(b["name"] for b in members if b["org_wide"])
    if org_wide:
        problems.append("org-wide GitHub binding(s) cannot be expressed as a repository list: " + ", ".join(org_wide))
    if not audiences:
        problems.append("no GitHub binding has an audience yet (bindings not reconciled)")
    if not repositories:
        problems.append("no GitHub binding names a repository")
    if len(audiences) > MAX_LIST or len(repositories) > MAX_LIST:
        problems.append(f"more than {MAX_LIST} audiences or repositories")
    if any(len(a) > MAX_AUDIENCE or re.search(r"\s", a) for a in audiences):
        problems.append("an audience is longer than 256 characters or contains whitespace")
    if any(not REPO_RE.match(r) for r in repositories):
        problems.append("a repository name does not match owner/name")
    return {"audiences": audiences, "repositories": repositories, "problems": problems}


def desired_entry(bindings: list) -> dict | None:
    """The jwt entry for the GitHub issuer, built by the applier's own function so the page shows exactly what the
    applier would write (audienceMatchPolicy included). None when there is nothing to trust yet."""
    fields = desired_fields(bindings)
    if not fields["audiences"] or not fields["repositories"]:
        return None
    return build_issuer_entry(ValidatedRequest(
        issuer=GITHUB_ISSUER, audiences=tuple(fields["audiences"]), repositories=tuple(fields["repositories"]),
        username_expression=USERNAME_EXPRESSION, requested_by="", based_on_hash=None))


def _issuer_url(entry) -> str:
    issuer = entry.get("issuer") if isinstance(entry, dict) else None
    return str(issuer.get("url", "")) if isinstance(issuer, dict) else ""


def merge_entry(configuration: dict, entry: dict) -> dict:
    """A deep copy of the live configuration with ONLY the GitHub entry upserted. Nothing else is added or removed."""
    merged = copy.deepcopy(configuration)
    jwt = merged["jwt"]
    for index, existing in enumerate(jwt):
        if _issuer_url(existing) == GITHUB_ISSUER:
            jwt[index] = copy.deepcopy(entry)
            break
    else:
        jwt.append(copy.deepcopy(entry))
    return merged


def _without_github(configuration: dict) -> dict:
    rest = copy.deepcopy(configuration)
    rest["jwt"] = [e for e in rest["jwt"] if _issuer_url(e) != GITHUB_ISSUER]
    return rest


def _dump(value) -> str:
    return yaml.safe_dump(value, default_flow_style=False, sort_keys=False)


def compute_diff(configuration: dict, entry: dict | None) -> dict:
    """Observed live configuration against the configuration after the upsert. `only_github_differs` is computed, not
    assumed: everything except GitHub-issuer entries is compared in canonical form."""
    existing = next((e for e in configuration["jwt"] if _issuer_url(e) == GITHUB_ISSUER), None)
    if entry is None:
        return {"merged": None, "lines": [], "changed": False, "only_github_differs": True, "github_state": "no desired entry",
                "untouched": _untouched(configuration)}
    merged = merge_entry(configuration, entry)
    lines = list(difflib.unified_diff(_dump(configuration).splitlines(), _dump(merged).splitlines(),
                                      "observed (live)", "desired (after apply)", lineterm="", n=3))
    return {"merged": merged, "lines": lines, "changed": canonical_json(configuration) != canonical_json(merged),
            "only_github_differs": canonical_json(_without_github(configuration)) == canonical_json(_without_github(merged)),
            "github_state": "absent" if existing is None else ("same" if existing == entry else "different"),
            "untouched": _untouched(configuration)}


def _untouched(configuration: dict) -> list:
    labels = [f"jwt issuer {_issuer_url(e) or '(no url)'}" for e in configuration["jwt"] if _issuer_url(e) != GITHUB_ISSUER]
    return labels + [f"{key} block" for key in configuration if key != "jwt"]


def desired_hash(fields: dict) -> str:
    """What the viewer saw, as a digest: the apply form carries it and the server recomputes it from the live bindings."""
    return canonical_hash({"issuer": GITHUB_ISSUER, "audiences": fields["audiences"], "repositories": fields["repositories"]})


def confirm_text(fields: dict) -> str:
    return f"APPLY {len(fields['audiences'])}"


# -- requests ----------------------------------------------------------------------------------------------------


def _request_view(item: dict) -> dict:
    meta, spec, status = item.get("metadata") or {}, item.get("spec") or {}, item.get("status") or {}
    phase = status.get("phase") or "Pending"
    cancelled = bool(spec.get("cancel"))
    return {
        "name": meta.get("name", ""), "created": meta.get("creationTimestamp", ""),
        "requested_by": spec.get("requestedBy", ""), "reason": spec.get("reason", ""),
        "audiences": len(spec.get("audiences") or []), "repositories": len(spec.get("repositories") or []),
        "based_on": spec.get("basedOnHash", ""), "cancel_requested": cancelled, "phase": phase,
        "message": str(status.get("message", ""))[:500], "mode": status.get("mode", ""),
        "started": status.get("startedAt", ""), "finished": status.get("finishedAt", ""),
        "nodes": [{"name": str(n.get("name", "")), "state": str(n.get("state", "")), "message": str(n.get("message", ""))[:300]}
                  for n in (status.get("nodes") or []) if isinstance(n, dict)],
        "cancellable": phase not in TERMINAL and phase != "Applying" and not cancelled,
        "in_flight": phase in IN_FLIGHT and not cancelled,
    }


def list_requests(limit: int = HISTORY_LIMIT) -> tuple[list, str]:
    """(newest first, error). An unreadable list is an error string, never a silently empty history."""
    try:
        items = kube.get_kube().list_custom_objects(GROUP, VERSION, PLURAL, trust_namespace())
    except Exception as e:  # noqa: BLE001
        return [], f"the requests could not be read: {e.__class__.__name__}"
    views = sorted((_request_view(i) for i in items), key=lambda v: (v["created"], v["name"]), reverse=True)
    return views[:limit], ""


def request_spec(fields: dict, who: str, reason: str, based_on: str) -> dict:
    spec = {"issuer": GITHUB_ISSUER, "audiences": list(fields["audiences"]), "repositories": list(fields["repositories"]),
            "usernameExpression": USERNAME_EXPRESSION, "requestedBy": who, "cancel": False}
    reason = reason.strip()[:MAX_REASON]
    if reason:
        spec["reason"] = reason
    if based_on:
        spec["basedOnHash"] = based_on
    return spec


def request_name(spec: dict, now: datetime) -> str:
    return f"ctr-{now.strftime('%Y%m%d%H%M%S')}-{canonical_hash(spec)[:8]}"


def create_request(fields: dict, who: str, reason: str, based_on: str) -> str:
    """Create one ClusterTrustRequest and return its name. A create, never a replace: a request is immutable. Raises
    kube.KubeConflict when the same content was submitted in the same second."""
    spec = request_spec(fields, who, reason, based_on)
    name = request_name(spec, _now())
    body = {"apiVersion": f"{GROUP}/{VERSION}", "kind": KIND, "metadata": {"name": name, "namespace": trust_namespace()},
            "spec": spec}
    kube.get_kube().create_custom_object(GROUP, VERSION, PLURAL, trust_namespace(), body)
    return name


def cancel_request(name: str) -> str:
    """Flag a request as cancelled. Returns "" on success, otherwise why nothing was done. Only spec.cancel is written,
    and never while the applier is applying: a half-applied change is the applier's to finish or roll back."""
    if not NAME_RE.match(name):
        return "that is not a request name."
    k = kube.get_kube()
    item = k.get_custom_object(GROUP, VERSION, PLURAL, trust_namespace(), name)
    if item is None:
        return f"{name} does not exist."
    view = _request_view(item)
    if view["phase"] == "Applying":
        return f"{name} is Applying and cannot be cancelled; the applier finishes or rolls it back."
    if view["phase"] in TERMINAL:
        return f"{name} is already {view['phase']}; there is nothing to cancel."
    if view["cancel_requested"]:
        return f"{name} is already marked for cancellation."
    k.patch_custom_object(GROUP, VERSION, PLURAL, trust_namespace(), name, {"spec": {"cancel": True}})
    return ""


# -- the page and the apply decision -----------------------------------------------------------------------------


def assess(bindings: list, bindings_error: str, groups, identity: str) -> dict:
    """Everything the page shows and the apply handler decides on, in one place so they cannot disagree. `can_apply` is
    true only when the feature is on, the viewer passes the gate, the live state is fresh and consistent, the request
    is expressible and valid, nothing is in flight, and there is an actual change."""
    enabled = trust_enabled()
    gate_ok, gate_code = gate(groups)
    observed = read_observed()
    fields = desired_fields(bindings)
    entry = desired_entry(bindings) if not bindings_error else None
    diff = compute_diff(observed["configuration"], entry) if observed["state"] == "ok" else None
    requests, requests_error = list_requests()
    in_flight = next((r for r in requests if r["in_flight"]), None)

    block = ""
    if not enabled or not gate_ok:
        block = GATE_TEXT[gate_code]
    elif bindings_error:
        block = "the bindings could not be read, so the desired state is unknown."
    elif observed["state"] != "ok":
        block = "the live state is unknown: " + observed["reason"] + "."
    elif not observed["fresh"]:
        block = "the live state is stale: " + observed["reason"] + ". Wait for the applier to report, then refresh."
    elif requests_error:
        block = requests_error + "."
    elif fields["problems"]:
        block = fields["problems"][0] + "."
    elif entry is None:
        block = "there is no GitHub binding to trust."
    elif not diff["only_github_differs"]:
        block = "the computed change touches more than the GitHub issuer entry, which this page refuses."
    elif not EMAIL_RE.match(identity or ""):
        block = "your identity is not an email address, which the request records as requestedBy."
    elif in_flight:
        block = f"request {in_flight['name']} is still {in_flight['phase']}."
    elif not diff["changed"]:
        block = "there is no change: the live configuration already contains the desired GitHub issuer entry."
    return {"enabled": enabled, "gate_ok": gate_ok, "gate_reason": GATE_TEXT.get(gate_code, ""),
            "required_group": required_group(), "observed": observed, "fields": fields, "entry": entry, "diff": diff,
            "requests": requests, "requests_error": requests_error, "can_apply": not block, "block_reason": block,
            "confirm_text": confirm_text(fields), "desired_hash": desired_hash(fields),
            "preview_yaml": _dump(diff["merged"]) if diff and diff["merged"] else "",
            "namespace": trust_namespace(), "observed_name": observed_configmap_name()}
