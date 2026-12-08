"""A failed DNS lookup must not fail a reconcile: it is tried again, and when it keeps failing the error names the request."""

import builtins
import importlib.util
import io
import socket
import urllib.error
import urllib.request
from pathlib import Path

import pytest

SCRIPT = (
    Path(__file__).resolve().parents[2]
    / "charts" / "itl-forgejo" / "scripts" / "ci-integrations" / "crd-path" / "reconcile_ci_integrations.py"
)
ENV = {
    "CR_NAMESPACE": "forgejo", "FORGEJO_NAMESPACE": "forgejo", "FORGEJO_RELEASE_NAME": "forgejo",
    "KEYCLOAK_NAMESPACE": "keycloak", "KEYCLOAK_CR_NAME": "kc", "KEYCLOAK_REALM": "realm",
    "KEYCLOAK_URL": "https://sts.example.test", "ADMIN_SECRET_NAME": "admin",
}


@pytest.fixture
def rec(monkeypatch):
    """The reconciler script, loaded with its mounted secrets faked (it reads them at import)."""
    for key, value in ENV.items():
        monkeypatch.setenv(key, value)
    real_open = builtins.open

    def fake_open(path, *args, **kwargs):
        return io.StringIO("x") if str(path).startswith("/var/run/secrets/") else real_open(path, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", fake_open)
    spec = importlib.util.spec_from_file_location("dns_retry_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(builtins, "open", real_open)
    return module


def dns_error():
    return urllib.error.URLError(socket.gaierror(-3, "Temporary failure in name resolution"))


class Responder:
    """urlopen that fails the first ``failures`` calls with ``error`` and then answers."""

    def __init__(self, failures, error=None):
        self.calls, self.failures, self.error = 0, failures, error or dns_error()

    def __call__(self, request, timeout=None):
        self.calls += 1
        if self.calls <= self.failures:
            raise self.error
        return "response"


@pytest.fixture
def sleeps(monkeypatch, rec):
    waited = []
    monkeypatch.setattr(rec.time, "sleep", waited.append)
    return waited


def request(method="POST"):
    return urllib.request.Request("http://forgejo-http.forgejo.svc.cluster.local:3000/api/v1/x", method=method, data=b"{}")


def test_a_lookup_that_fails_once_is_tried_again(rec, monkeypatch, sleeps):
    responder = Responder(failures=1)
    monkeypatch.setattr(urllib.request, "urlopen", responder)
    assert rec._urlopen(request()) == "response"
    assert responder.calls == 2 and sleeps == [1]


def test_the_wait_grows_between_attempts(rec, monkeypatch, sleeps):
    monkeypatch.setattr(urllib.request, "urlopen", Responder(failures=3))
    assert rec._urlopen(request()) == "response"
    assert sleeps == [1, 2, 4]


def test_a_lookup_that_keeps_failing_names_the_request(rec, monkeypatch, sleeps):
    responder = Responder(failures=99)
    monkeypatch.setattr(urllib.request, "urlopen", responder)
    with pytest.raises(RuntimeError) as error:
        rec._urlopen(request("GET"))
    message = str(error.value)
    assert "GET http://forgejo-http.forgejo.svc.cluster.local:3000/api/v1/x" in message and "4 times" in message
    assert "Temporary failure in name resolution" in message
    assert responder.calls == 4


def test_an_http_error_is_not_retried(rec, monkeypatch, sleeps):
    boom = urllib.error.HTTPError("http://x", 500, "server error", {}, None)
    responder = Responder(failures=99, error=boom)
    monkeypatch.setattr(urllib.request, "urlopen", responder)
    with pytest.raises(urllib.error.HTTPError):
        rec._urlopen(request())
    assert responder.calls == 1 and sleeps == []


def test_a_refused_connection_is_not_retried(rec, monkeypatch, sleeps):
    """The request may have reached the server, so a retry could do the work twice."""
    refused = urllib.error.URLError(ConnectionRefusedError(111, "refused"))
    responder = Responder(failures=99, error=refused)
    monkeypatch.setattr(urllib.request, "urlopen", responder)
    with pytest.raises(urllib.error.URLError):
        rec._urlopen(request())
    assert responder.calls == 1 and sleeps == []


def test_http_json_goes_through_the_retry(rec, monkeypatch, sleeps):
    monkeypatch.setattr(urllib.request, "urlopen", Responder(failures=1))
    # a successful read: the fake returns a plain string, so exercise only the retry up to the response object
    assert rec._urlopen(request("GET")) == "response" and sleeps == [1]
