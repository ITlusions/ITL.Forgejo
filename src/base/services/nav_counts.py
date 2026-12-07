"""Count badges for the sidebar (``.side-badge``): one cached lookup per nav entry.

The sidebar asks ``get_counts()`` on every page render. Each count comes from a *provider*, a
zero-argument callable returning ``int`` (show the badge) or ``None`` (no badge: the source is
unreadable or has nothing to count). Results are cached for ``TTL_SECONDS`` and refreshed under a lock,
so a burst of page loads costs one provider call per key, and a provider that raises or returns
something that is not an int simply yields no badge. Real data only: never return a made-up number.

Keys (also the keys of the dict ``get_counts`` returns):

    ``integrations``     CIIntegration count. Provided here (default provider below).
    ``runners``          provided by the runners area:        ``nav_counts.register_provider("runners", fn)``
    ``identity``         provided by the identity area:       ``nav_counts.register_provider("identity", fn)``
    ``access_failures``  provided by the access-failures area: ``nav_counts.register_provider("access_failures", fn)``

An area registers its provider once, at import time of its service module (the skeleton service module
of each area already does this with a stub returning None; replace the stub body)::

    from base.services import nav_counts

    def nav_count() -> int | None:
        ...                      # cheap or itself cached; None when unreadable
    nav_counts.register_provider("runners", nav_count)

Providers run on the request thread of whoever renders a page after the cache expired, so keep them
cheap (reuse the area's own cache). Never raise secrets or log them.
"""

import threading
import time
from collections.abc import Callable

TTL_SECONDS = 5.0
KEYS = ("integrations", "runners", "identity", "access_failures")

_lock = threading.RLock()
_providers: dict[str, Callable[[], int | None]] = {}
_cache: dict[str, tuple[float, int | None]] = {}


def _integrations_count() -> int | None:
    """Number of CIIntegration resources. list_ciintegrations() cannot tell "unreadable" from "none"
    (it returns [] on a Kubernetes error), so an empty list gives no badge rather than a false 0."""
    # Late import: keeps this module importable without the Kubernetes client.
    from base.services import ciintegrations

    return len(ciintegrations.list_ciintegrations()) or None


def _no_count() -> None:
    return None


def register_provider(key: str, provider: Callable[[], int | None]) -> None:
    """Install (or replace) the provider for one nav key and drop its cached value."""
    if key not in KEYS:
        raise KeyError(f"unknown nav count key {key!r}; expected one of {KEYS}")
    with _lock:
        _providers[key] = provider
        _cache.pop(key, None)


def reset() -> None:
    """Default providers and an empty cache (tests)."""
    with _lock:
        _providers.clear()
        _providers.update({"integrations": _integrations_count, "runners": _no_count,
                           "identity": _no_count, "access_failures": _no_count})
        _cache.clear()


def _clean(value) -> int | None:
    # bool is an int subclass: True must not become a badge "1"; negatives are meaningless.
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def count_for(key: str) -> int | None:
    now = time.monotonic()
    with _lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < TTL_SECONDS:
            return hit[1]
        provider = _providers.get(key, _no_count)
        # Held across the call on purpose: concurrent renders wait for one refresh instead of each
        # hitting the source. Providers are documented as cheap.
        try:
            value = _clean(provider())
        except Exception:  # noqa: BLE001 - a badge must never break a page
            value = None
        _cache[key] = (now, value)
        return value


def get_counts() -> dict[str, int | None]:
    return {key: count_for(key) for key in KEYS}


reset()
