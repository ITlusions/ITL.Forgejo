"""Access failures: rejected registry pulls and pushes against git.itlusions.com.

There is NO reliable source for this today, so every function here is truthfully empty. What the
live cluster logs (investigated read-only, 2026-12-07):

* Forgejo pod (namespace forgejo): one line per request ("router: completed PUT /v2/<org>/<img>/...
  401 Unauthorized"), no user name, no token identity, and only the last ~25 minutes survive (the
  container stdout is capped to about 1000 lines).
* Traefik (namespace traefik, access log on, common format, about 21 h and 22k lines): client IP,
  user agent and status, no user name; the Authorization header is not logged.
* A 401 on /v2/ or on a blob/manifest path is the NORMAL first leg of the docker bearer-token
  handshake (the client retries with a token and succeeds), so it cannot be told apart from a real
  denial. 403 on /v2/ occurred once in 21 h, an internet scanner probing /v2/.env.

So a rejected push or pull cannot be attributed to an integration (no identity) and cannot be
separated from the handshake (no result of the retry per client). Guessing would invent failures.
To get a real source: enable Forgejo's access/auth failure logging with the user name (for example
[log] ENABLE_ACCESS_LOG=true with an ACCESS_LOG_TEMPLATE that carries .Identity, plus a log sink
that keeps more than the pod stdout), or ship the Traefik access log in JSON with the Authorization
username field kept. Until then `list_failures` returns [] and the page says so.
"""

from base.services import nav_counts

SOURCE_AVAILABLE = False
MISSING_SOURCE = (
    "No log that identifies who a rejected registry request belongs to is available. The Forgejo pod log and "
    "the Traefik access log record the request path and status but not the user, and a 401 on /v2/ is the "
    "normal first step of every docker login handshake, so real denials cannot be told apart from it.")
HOW_TO_ENABLE = (
    "Enable Forgejo access logging with the authenticated user name ([log] ENABLE_ACCESS_LOG = true and an "
    "ACCESS_LOG_TEMPLATE that includes the identity) and keep that log beyond the pod's stdout, or ship the "
    "Traefik access log as JSON with the authenticated user kept.")


def list_failures(hours: int = 24, integration: str | None = None) -> list[dict]:
    """Rejected registry requests of the last ``hours`` hours, newest first.

    Each item: when (ISO), integration, operation ('docker push' | 'docker pull'), run ('' unless
    genuinely known), error. A request is attributed to an integration only when its identity is known
    (a bot user name equal to a CIIntegration's forgejoUsername), never guessed. With no reliable source
    this is always []."""
    return []


def last_result(integration: str, operation: str) -> dict | None:
    """Most recent real outcome of ``operation`` for ``integration`` (the item shape of list_failures),
    or None when nothing is known. Always None without a source."""
    return None


def nav_count() -> int | None:
    """Sidebar badge: None (no badge), because 0 would claim "no failures" when we cannot see any."""
    return None


nav_counts.register_provider("access_failures", nav_count)