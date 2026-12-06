"""The running build: set by the image (APP_VERSION and APP_REVISION build args), empty for a local run."""

import os


def version() -> str:
    return os.environ.get("APP_VERSION", "")


def revision() -> str:
    return os.environ.get("APP_REVISION", "")


def label() -> str:
    """Short text for the portal footer, e.g. "v0.1.1 (a4f24a6)". Empty when the build set no version."""
    if not version():
        return ""
    short = revision()[:7] if revision() not in ("", "unknown") else ""
    return f"v{version().lstrip('v')}" + (f" ({short})" if short else "")


def info() -> dict:
    return {"version": version() or "dev", "revision": revision() or "unknown"}
