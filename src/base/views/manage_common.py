"""Template plumbing shared by the /manage pages of this area.

The layout helpers return finished HTML strings. Jinja autoescape would escape them again, so they are
wrapped in ``Markup`` here and handed to every template as plain callables. Strings that the legacy
receiver did not escape (``_account_url``) stay unescaped on purpose, to keep the output identical.
"""

import urllib.parse

from flask import render_template, request
from markupsafe import Markup

from base import layout


def _markup(fn):
    def wrapper(*args, **kwargs):
        return Markup(fn(*args, **kwargs))
    return wrapper


HELPERS = {
    "phase_pill": _markup(layout._phase_pill),
    "when": _markup(layout._when),
    "account_url": _markup(layout._account_url),
    "modal": _markup(layout._modal),
    "confirm_field": _markup(layout._confirm_field),
    "ago": layout._ago,
    "ci_repo_label": layout._ci_repo_label,
}


def render(template: str, **context) -> str:
    return render_template(template, **HELPERS, **context)


def display_name(identity: str) -> str:
    """Greeting name. The legacy receiver falls back to the local part of the email, unlike the
    shared ``portal.display_name`` which returns the whole identity."""
    preferred = (request.headers.get("X-Auth-Request-Preferred-Username") or "").strip()
    return preferred or identity.split("@", 1)[0]


def query_params() -> dict:
    """First value per key, exactly how the legacy do_GET parsed the query string (blank values dropped)."""
    parsed = urllib.parse.parse_qs(request.query_string.decode("utf-8", "replace"))
    return {key: values[0] for key, values in parsed.items()}
