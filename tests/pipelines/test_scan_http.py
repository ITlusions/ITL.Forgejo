"""Scan HTTP behaviour against a local fake GitHub: keep-alive, retries, partial failure, banner rule, rate limit."""

import http.server
import json
import threading
from urllib.parse import unquote

import pytest

import base.services.pipelines as svc
from base.services.pipelines import (
    GithubClient,
    GithubError,
    RateGuard,
    scan_repo_pipelines,
    summarize_failures,
)

WORKFLOW = "name: CI\non: [push]\njobs:\n  b:\n    runs-on: x\n    steps:\n      - uses: actions/checkout@v4\n"


class Fake(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.routes: dict = {}      # path -> list of (status, body, headers), last one repeats
        self.hits: list = []
        self.connections = 0
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def add(self, path, *answers):
        self.routes[path] = list(answers)

    def client(self, **kw):
        kw.setdefault("sleep", lambda _s: None)
        return GithubClient("tok", host="127.0.0.1", port=self.server_address[1], scheme="http", **kw)


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def setup(self):
        super().setup()
        self.server.connections += 1

    def log_message(self, *args):
        pass

    def do_GET(self):
        path = unquote(self.path)
        self.server.hits.append(path)
        answers = self.server.routes.get(path)
        if answers is None:
            status, body, headers = 404, b"{}", {}
        else:
            status, body, headers = answers.pop(0) if len(answers) > 1 else answers[0]
        if isinstance(body, str):
            body = body.encode()
        if status == "drop":  # connection reset without an answer
            self.close_connection = True
            self.connection.close()
            return
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        for key, value in headers.items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture()
def fake():
    server = Fake()
    yield server
    server.shutdown()
    server.server_close()


def tree(*paths):
    return json.dumps({"tree": [{"type": "blob", "path": p} for p in paths]})


def test_keepalive_reuses_one_connection(fake):
    fake.add("/repos/o/r/tags", (200, "[]", {}))
    client = fake.client()
    for _ in range(5):
        client.get_json("/repos/o/r/tags")
    assert fake.connections == 1


def test_retries_5xx_then_succeeds(fake):
    fake.add("/x", (503, "{}", {}), (502, "{}", {}), (200, '{"ok": 1}', {}))
    assert fake.client().get_json("/x") == {"ok": 1}
    assert len(fake.hits) == 3


def test_retries_dropped_connection(fake):
    fake.add("/x", ("drop", "", {}), (200, '{"ok": 2}', {}))
    assert fake.client().get_json("/x") == {"ok": 2}


def test_gives_up_after_attempts_with_backoff(fake):
    fake.add("/x", (500, "{}", {}))
    sleeps = []
    client = fake.client(attempts=3, backoff=1.0, sleep=sleeps.append)
    with pytest.raises(GithubError) as err:
        client.get("/x")
    assert err.value.status == 0 and "3 attempts" in str(err.value)
    assert sleeps == [1.0, 2.0] and len(fake.hits) == 3


def test_dns_failure_is_retried_not_raised_raw(monkeypatch):
    import socket
    calls = []

    class Boom:
        def request(self, *a, **k):
            calls.append(1)
            raise socket.gaierror(-3, "Temporary failure in name resolution")

        def close(self):
            pass
    client = GithubClient("t", attempts=3, sleep=lambda _s: None)
    monkeypatch.setattr(client, "_connection", lambda: Boom())
    with pytest.raises(GithubError) as err:
        client.get("/x")
    assert len(calls) == 3 and "gaierror" in str(err.value)


def test_client_error_is_not_retried(fake):
    fake.add("/x", (403, "{}", {}))
    with pytest.raises(GithubError) as err:
        fake.client().get("/x")
    assert err.value.status == 403 and not err.value.rate_limited and len(fake.hits) == 1


def test_rate_limit_headers_trip_guard(fake):
    fake.add("/a", (200, "{}", {"X-RateLimit-Remaining": "3"}))
    guard = RateGuard()
    fake.client(guard=guard).get("/a")
    assert guard.hit
    fake.add("/b", (200, "{}", {"X-RateLimit-Remaining": "4000"}))
    guard = RateGuard()
    fake.client(guard=guard).get("/b")
    assert not guard.hit
    fake.add("/c", (403, "{}", {"X-RateLimit-Remaining": "0"}))
    with pytest.raises(GithubError) as err:
        fake.client().get("/c")
    assert err.value.rate_limited


def test_scan_repo_reads_workflow_and_skips_empty_repo_quickly(fake):
    fake.add("/repos/o/a/git/trees/HEAD?recursive=1", (200, tree(".github/workflows/ci.yml", "README.md"), {}))
    fake.add("/repos/o/a/contents/.github/workflows/ci.yml", (200, WORKFLOW, {}))
    fake.add("/repos/o/plain/git/trees/HEAD?recursive=1", (200, tree("README.md"), {}))
    client = fake.client()
    found = scan_repo_pipelines(client, "o", "a")
    assert found["workflows"][0]["file"].endswith("ci.yml")
    fake.hits.clear()
    assert scan_repo_pipelines(client, "o", "plain")["workflows"] == []
    assert fake.hits == ["/repos/o/plain/git/trees/HEAD?recursive=1"]


def run_scan(monkeypatch, fake, names, orgs=("o",)):
    monkeypatch.setattr(svc, "ALLOWED_ORGS", set(orgs))
    monkeypatch.setattr(svc, "github_app_configured", lambda: True)
    monkeypatch.setattr(svc, "installation_token", lambda org: "tok")
    monkeypatch.setattr(svc, "list_installation_repos", lambda org: names)
    return svc.fetch_pipelines(lambda **k: None, client_factory=lambda token, guard: fake.client(guard=guard))


def test_partial_failure_is_counted_and_listed(monkeypatch, fake):
    ok = "/repos/o/ok/git/trees/HEAD?recursive=1"
    fake.add(ok, (200, tree(".github/workflows/ci.yml"), {}))
    fake.add("/repos/o/ok/contents/.github/workflows/ci.yml", (200, WORKFLOW, {}))
    fake.add("/repos/o/gone/git/trees/HEAD?recursive=1", (404, "{}", {}))
    fake.add("/repos/o/empty/git/trees/HEAD?recursive=1", (409, '{"message": "Git Repository is empty."}', {}))
    repos, _, scanned, report = run_scan(monkeypatch, fake, ["ok", "gone", "empty"])
    assert scanned == 3 and {r["repo"] for r in repos} == {"o/ok", "o/empty"}
    assert report["failed"] == 1 and "o/gone" in report["failures"][0]["reason"]
    assert report["error"] == "" and not report["rate_limited"]  # one 404 is not a permission problem


def test_banner_only_when_most_repos_are_forbidden(monkeypatch, fake):
    for name in ("a", "b", "c"):
        fake.add(f"/repos/o/{name}/git/trees/HEAD?recursive=1", (403, "{}", {}))
    _, _, _, report = run_scan(monkeypatch, fake, ["a", "b", "c"])
    assert report["failed"] == 3 and "contents: read" in report["error"]
    assert summarize_failures([("o/a", 403, "x")], 5, False)["error"] == ""
    assert "contents: read" in summarize_failures([("o/a", 403, "x")] * 3, 5, False)["error"]
    assert summarize_failures([("o/a", 404, "x")] * 5, 5, False)["error"] == ""


def test_rate_limit_stops_scan_gracefully(monkeypatch, fake):
    names = [f"r{i}" for i in range(6)]
    for name in names:
        fake.add(f"/repos/o/{name}/git/trees/HEAD?recursive=1", (200, tree("README.md"), {"X-RateLimit-Remaining": "2"}))
    monkeypatch.setattr(svc, "MAX_SCAN_WORKERS", 1)
    repos, _, scanned, report = run_scan(monkeypatch, fake, names)
    assert report["rate_limited"] and report["skipped"] >= 4 and len(repos) < 6 and scanned == 6
    assert report["failed"] == 0


def test_failures_capped_in_report():
    report = summarize_failures([(f"o/{i}", 500, f"o/{i}: x") for i in range(12)], 12, False)
    assert report["failed"] == 12 and len(report["failures"]) == svc.MAX_FAILURES_SHOWN

