"""Small helpers for the integrations tests."""

import html
import re
import urllib.parse

from manage.support import IDENTITY, make_cr, run_new

__all__ = ["IDENTITY", "account", "audits", "deletes", "form", "get", "make_cr", "patches", "post", "text_of"]


def get(world, client, path, identity=IDENTITY):
    (status, page), _log = run_new(world, client, "GET", path, identity=identity)
    return status, page


def post(world, client, path, *pairs, identity=IDENTITY):
    (status, page), log = run_new(world, client, "POST", path, form(*pairs), identity=identity)
    return status, page, log


def form(*pairs):
    return urllib.parse.urlencode(pairs).encode()


def account(world, client, name, tab="", ns="forgejo"):
    suffix = f"&tab={tab}" if tab else ""
    return get(world, client, f"/manage/accounts?ns={ns}&name={name}{suffix}")


def audits(log):
    return [entry[1:] for entry in log if entry[0] == "audit"]


def patches(log):
    return [entry for entry in log if entry[0] == "patch"]


def deletes(log):
    return [entry for entry in log if entry[0] == "delete"]


def text_of(page):
    """The visible text of a page, enough to assert wording without caring about markup."""
    page = re.sub(r"(?s)<(script|style)\b.*?</\1>", " ", page)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", page)))
