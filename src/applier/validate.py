"""Re-validation of a ClusterTrustRequest spec in code.

The CRD has CEL rules, but the applier is the only component holding Talos credentials, so it never relies on
admission alone: anyone able to write the object (or a CRD that was installed without the rules) must not be able
to steer what goes into the API server configuration. Everything here is a pure function.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

GITHUB_ISSUER = "https://token.actions.githubusercontent.com"
USERNAME_EXPRESSION = "'gh:' + claims.repository"

MAX_AUDIENCES = 200
MAX_REPOSITORIES = 200
MAX_AUDIENCE_LENGTH = 256
# GitHub allows 39 + 1 + 100 characters; anything longer is hostile, and the cap keeps the regex cheap.
MAX_REPOSITORY_LENGTH = 140
MAX_REASON_LENGTH = 500
MAX_EMAIL_LENGTH = 254

REPOSITORY_RE = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
HASH_RE = re.compile(r"[0-9a-f]{64}")
EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
_WHITESPACE_RE = re.compile(r"\s")

ALLOWED_SPEC_KEYS = frozenset({
    "issuer", "audiences", "repositories", "usernameExpression", "requestedBy", "reason", "basedOnHash", "cancel",
})


class ValidationError(Exception):
    """The request is not acceptable. `reasons` is safe to show (it never echoes more than a short prefix)."""

    def __init__(self, reasons: list[str]):
        self.reasons = reasons
        super().__init__("; ".join(reasons))


@dataclass(frozen=True)
class ValidatedRequest:
    issuer: str
    audiences: tuple[str, ...]
    repositories: tuple[str, ...]
    username_expression: str
    requested_by: str
    based_on_hash: str | None


def _shown(value: object) -> str:
    """A short, printable rendition of an untrusted value for an error message."""
    text = repr(value)
    return text if len(text) <= 40 else text[:37] + "..."


def _string_list(spec: dict, key: str, maximum: int, reasons: list[str]) -> list[str]:
    value = spec.get(key)
    if not isinstance(value, list):
        reasons.append(f"{key} must be a list")
        return []
    # Count before touching any element, so a huge list costs nothing.
    if not 1 <= len(value) <= maximum:
        reasons.append(f"{key} must hold 1 to {maximum} entries (got {len(value)})")
        return []
    if not all(isinstance(item, str) for item in value):
        reasons.append(f"{key} entries must all be strings")
        return []
    return value


def validate_request(spec: object, allowed_issuers: frozenset[str] | set[str] | tuple[str, ...]) -> ValidatedRequest:
    """Return the validated request or raise ValidationError listing every problem found."""
    if not isinstance(spec, dict):
        raise ValidationError(["spec must be an object"])
    reasons: list[str] = []

    unknown = sorted(str(k)[:30] for k in spec if k not in ALLOWED_SPEC_KEYS)
    if unknown:
        reasons.append(f"unknown spec fields: {', '.join(unknown[:5])}")

    issuer = spec.get("issuer")
    # The allow-list can only narrow: the merge code is written for the GitHub entry and nothing else, so an
    # operator misconfiguration of APPLIER_ALLOWED_ISSUERS must not open a way to rewrite another issuer.
    if not isinstance(issuer, str) or issuer not in allowed_issuers or issuer != GITHUB_ISSUER:
        reasons.append(f"issuer {_shown(issuer)} is not allowed")

    if spec.get("usernameExpression") != USERNAME_EXPRESSION:
        reasons.append("usernameExpression must be exactly " + USERNAME_EXPRESSION)

    audiences = _string_list(spec, "audiences", MAX_AUDIENCES, reasons)
    for audience in audiences:
        if not 1 <= len(audience) <= MAX_AUDIENCE_LENGTH:
            reasons.append(f"audience length must be 1 to {MAX_AUDIENCE_LENGTH}")
            break
        if _WHITESPACE_RE.search(audience) or not audience.isprintable():
            reasons.append(f"audience {_shown(audience)} holds whitespace or control characters")
            break
    if len(set(audiences)) != len(audiences):
        reasons.append("audiences hold duplicates")

    repositories = _string_list(spec, "repositories", MAX_REPOSITORIES, reasons)
    for repository in repositories:
        if len(repository) > MAX_REPOSITORY_LENGTH or not REPOSITORY_RE.fullmatch(repository):
            reasons.append(f"repository {_shown(repository)} is not owner/name")
            break
        if any(part in (".", "..") for part in repository.split("/")):
            reasons.append(f"repository {_shown(repository)} has a dot-only component")
            break
    # GitHub treats owner and repository names case-insensitively, so Org/Repo and org/repo are one repository.
    if len({r.lower() for r in repositories}) != len(repositories):
        reasons.append("repositories hold duplicates")

    requested_by = spec.get("requestedBy")
    if not isinstance(requested_by, str) or len(requested_by) > MAX_EMAIL_LENGTH or not EMAIL_RE.fullmatch(requested_by):
        reasons.append("requestedBy must be an email address")

    reason = spec.get("reason")
    if reason is not None and (not isinstance(reason, str) or len(reason) > MAX_REASON_LENGTH):
        reasons.append(f"reason must be a string of at most {MAX_REASON_LENGTH} characters")

    based_on = spec.get("basedOnHash")
    if based_on is not None and (not isinstance(based_on, str) or not HASH_RE.fullmatch(based_on)):
        reasons.append("basedOnHash must be a lowercase sha256 hex digest")

    if reasons:
        raise ValidationError(reasons)
    return ValidatedRequest(
        issuer=issuer, audiences=tuple(audiences), repositories=tuple(repositories),
        username_expression=USERNAME_EXPRESSION, requested_by=requested_by, based_on_hash=based_on,
    )


def check_fresh(request: ValidatedRequest, live_hash: str) -> None:
    """Optimistic concurrency: refuse when the page the manager looked at is no longer the live state."""
    if request.based_on_hash is not None and request.based_on_hash != live_hash:
        raise ValidationError(["stale: the live configuration changed since the page was opened, re-open the page"])
