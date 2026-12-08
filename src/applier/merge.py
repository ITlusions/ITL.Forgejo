"""Pure merge of the requested GitHub issuer into the live KubeAuthenticationConfig `configuration`.

Talos replaces the whole `configuration` object when the document is patched, so the applier always sends the
complete result: a deep copy of what the node has now, with exactly one jwt entry upserted. `prove_only_issuer_changed`
is the guard that makes that claim checkable instead of assumed.
"""

from __future__ import annotations

import copy
import hashlib
import json

from .validate import ValidatedRequest


class MergeError(Exception):
    """The live document or the merge result is not something the applier is willing to send."""


def canonical_json(value: object) -> str:
    """Stable text form: sorted keys, no whitespace, so equal structures hash equal on every run and host."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def configuration_hash(configuration: object) -> str:
    return hashlib.sha256(canonical_json(configuration).encode("utf-8")).hexdigest()


def _issuer_url(entry: object) -> str | None:
    if isinstance(entry, dict) and isinstance(entry.get("issuer"), dict):
        url = entry["issuer"].get("url")
        return url if isinstance(url, str) else None
    return None


def issuer_urls(configuration: dict) -> list[str]:
    """Issuer URLs in jwt order. Entries without a readable URL are reported as an empty string, never skipped."""
    jwt = configuration.get("jwt") or []
    return [_issuer_url(entry) or "" for entry in jwt]


def build_issuer_entry(request: ValidatedRequest) -> dict:
    """The jwt entry for the requested issuer.

    The repository allow-list is a claim validation rule rather than part of the username so a token from any other
    repository is rejected by the API server instead of merely getting an unused identity. Repository names reach
    the expression only after the strict owner/name regex, which cannot contain a quote.
    """
    repositories = sorted(request.repositories)
    audiences = sorted(request.audiences)
    quoted = ", ".join("'" + repository + "'" for repository in repositories)
    issuer: dict = {"url": request.issuer, "audiences": audiences}
    if len(audiences) > 1:
        # kube-apiserver refuses several audiences without an explicit match policy.
        issuer["audienceMatchPolicy"] = "MatchAny"
    return {
        "issuer": issuer,
        "claimValidationRules": [{
            "expression": f"claims.repository in [{quoted}]",
            "message": "repository is not on the cluster trust allow-list",
        }],
        "claimMappings": {"username": {"expression": request.username_expression}},
    }


def check_live_configuration(configuration: object, issuer: str) -> dict:
    """Refuse a live document the merge cannot reason about, instead of guessing at its shape."""
    if not isinstance(configuration, dict):
        raise MergeError("live configuration is not an object")
    jwt = configuration.get("jwt")
    if jwt is not None and not isinstance(jwt, list):
        raise MergeError("live jwt is not a list")
    urls = issuer_urls(configuration)
    if any(not url for url in urls):
        raise MergeError("a live jwt entry has no issuer url")
    if urls.count(issuer) > 1:
        raise MergeError("live configuration already holds the requested issuer more than once")
    if not [url for url in urls if url != issuer]:
        raise MergeError("live configuration holds no other issuer, refusing to proceed")
    return configuration


def merge_configuration(live: dict, request: ValidatedRequest) -> dict:
    """Deep copy of `live` with the request's issuer entry replaced in place or appended; nothing else touched."""
    check_live_configuration(live, request.issuer)
    merged = copy.deepcopy(live)
    entry = build_issuer_entry(request)
    jwt = merged.setdefault("jwt", [])
    for index, existing in enumerate(jwt):
        if _issuer_url(existing) == request.issuer:
            jwt[index] = entry
            break
    else:
        jwt.append(entry)
    prove_only_issuer_changed(live, merged, request.issuer)
    return merged


def diff_paths(old: object, new: object, path: str = "") -> list[str]:
    """Every path at which two JSON-like structures differ. Lists are compared by index."""
    if isinstance(old, dict) and isinstance(new, dict):
        found: list[str] = []
        for key in sorted(set(old) | set(new), key=str):
            child = f"{path}.{key}" if path else str(key)
            if key not in old or key not in new:
                found.append(child)
            else:
                found.extend(diff_paths(old[key], new[key], child))
        return found
    if isinstance(old, list) and isinstance(new, list):
        found = []
        for index in range(max(len(old), len(new))):
            child = f"{path}[{index}]"
            if index >= len(old) or index >= len(new):
                found.append(child)
            else:
                found.extend(diff_paths(old[index], new[index], child))
        return found
    return [] if canonical_json(old) == canonical_json(new) else [path or "<root>"]


def _without_issuer(configuration: dict, issuer: str) -> dict:
    stripped = copy.deepcopy(configuration)
    if "jwt" in stripped:
        stripped["jwt"] = [e for e in stripped["jwt"] if _issuer_url(e) != issuer]
        if not stripped["jwt"]:
            del stripped["jwt"]
    return stripped


def prove_only_issuer_changed(live: dict, merged: dict, issuer: str) -> list[str]:
    """Raise unless `merged` differs from `live` only by the one jwt entry for `issuer`.

    Two independent checks: everything except that entry must be byte-identical in canonical form (this covers the
    Keycloak entry, its position, and the anonymous block), and the computed diff paths must all sit inside jwt.
    Returns the diff paths so the caller can put them in a status message.
    """
    if canonical_json(_without_issuer(live, issuer)) != canonical_json(_without_issuer(merged, issuer)):
        raise MergeError("the merge changed something other than the requested issuer entry")
    if issuer_urls(merged).count(issuer) != 1:
        raise MergeError("the merge result must hold the requested issuer exactly once")
    live_urls = issuer_urls(live)
    expected_index = live_urls.index(issuer) if issuer in live_urls else len(live_urls)
    if issuer_urls(merged).index(issuer) != expected_index:
        raise MergeError("the requested issuer entry moved to a different position")
    paths = diff_paths(live, merged)
    # An empty diff is fine: the issuer entry is already exactly as requested.
    if any(not (p == "jwt" or p.startswith("jwt[")) for p in paths):
        raise MergeError("the computed diff is not confined to the jwt issuer entry")
    return paths
