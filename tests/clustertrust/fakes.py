"""Shared fakes for the cluster trust tests: a fake Kubernetes client, the live document and the bindings."""

import json
from datetime import UTC, datetime

import pytest
import yaml

from base.app import create_app
from base.services import audit, cluster_trust, kube, nav_counts
from base.services import identity as identity_service

EMAIL = "manager@example.test"
GROUP = "trust-admins"
NOW = datetime(2026, 12, 7, 12, 0, 0, tzinfo=UTC)
OBSERVED_NAME = "rel-cluster-trust-observed"
GITHUB = "https://token.actions.githubusercontent.com"
KEYCLOAK = "https://sts.itlusions.com/realms/itlusions"
SECRET_MARKER = "SUPER-SECRET-GROUP-HEADER-VALUE"

LIVE_CONFIGURATION = {
    "anonymous": {"enabled": True, "conditions": [{"path": "/livez"}, {"path": "/readyz"}, {"path": "/healthz"}]},
    "jwt": [{"issuer": {"url": KEYCLOAK, "audiences": ["kubernetes-oidc"]},
             "claimMappings": {"username": {"claim": "preferred_username", "prefix": ""}, "groups": {"claim": "groups"}}}],
}


def live_document(configuration=None) -> str:
    return yaml.safe_dump({"apiVersion": "v1alpha1", "kind": "KubeAuthenticationConfig",
                           "configuration": configuration or LIVE_CONFIGURATION}, sort_keys=False)


def observed_configmap(configuration=None, observed_at=NOW, mode="plan", hash_override=None) -> dict:
    cfg = configuration or LIVE_CONFIGURATION
    return {"metadata": {"name": OBSERVED_NAME}, "data": {
        "document": live_document(cfg), "hash": hash_override or cluster_trust.canonical_hash(cfg),
        "observedAt": observed_at.isoformat().replace("+00:00", "Z"), "mode": mode,
        "nodes": json.dumps([{"name": "itl-cp01", "ok": True, "message": ""}])}}


def binding_cr(name, *, repo_name="", repo_names=None, strategy="github-oidc", audience="u:1:abc", read_audience="u:1:def"):
    spec = {"clientId": name, "forgejoUsername": f"{name}-bot", "org": "ITlusions", "repoOrg": "ITlusions",
            "authStrategy": strategy, "repoProvider": "github", "accessLevel": "write", "teamName": "ci-publishers"}
    if repo_name:
        spec["repoName"] = repo_name
    if repo_names:
        spec["repoNames"] = repo_names
    return {"metadata": {"namespace": "forgejo", "name": name, "creationTimestamp": "2026-12-05T10:00:00Z"}, "spec": spec,
            "status": {"phase": "Ready", "audience": audience, "readAudience": read_audience}}


class FakeKube:
    def __init__(self):
        self.crs = [binding_cr("cli-ci", repo_name="ITL.CLI"),
                    binding_cr("multi-ci", repo_names=["a", "b"], audience="u:2:abc", read_audience="u:2:def")]
        self.requests = []
        self.configmaps = {OBSERVED_NAME: observed_configmap()}
        self.created, self.patched, self.fail_configmap = [], [], False

    def list_custom_objects(self, _g, _v, plural, _ns):
        return list(self.crs if plural == "ciintegrations" else self.requests)

    def get_custom_object(self, _g, _v, plural, _ns, name):
        items = self.crs if plural == "ciintegrations" else self.requests
        return next((i for i in items if i["metadata"]["name"] == name), None)

    def create_custom_object(self, _g, _v, _p, _ns, body):
        if any(r["metadata"]["name"] == body["metadata"]["name"] for r in self.requests):
            raise kube.KubeConflict("exists")
        self.created.append(body)
        self.requests.append({**body, "status": {}})

    def patch_custom_object(self, _g, _v, _p, _ns, name, body):
        self.patched.append((name, body))
        self.get_custom_object(_g, _v, _p, _ns, name)["spec"].update(body["spec"])

    def get_configmap(self, _ns, name):
        if self.fail_configmap and name == OBSERVED_NAME:
            raise RuntimeError("apiserver down")
        return self.configmaps.get(name)


def request_object(name, phase="", cancel=False, created="2026-12-07T11:00:00Z"):
    return {"metadata": {"name": name, "creationTimestamp": created},
            "spec": {"issuer": GITHUB, "audiences": ["x"], "repositories": ["o/r"], "requestedBy": EMAIL, "cancel": cancel},
            "status": {"phase": phase} if phase else {}}


@pytest.fixture
def world(monkeypatch):
    fake = FakeKube()
    monkeypatch.setattr(kube, "get_kube", lambda: fake)
    monkeypatch.setattr(identity_service, "CR_NAMESPACE", "forgejo")
    monkeypatch.setattr(cluster_trust, "_now", lambda: NOW)
    monkeypatch.setenv("CLUSTER_TRUST_ENABLED", "true")
    monkeypatch.setenv("CLUSTER_TRUST_REQUIRED_GROUP", GROUP)
    monkeypatch.setenv("CLUSTER_TRUST_NAMESPACE", "forgejo")
    monkeypatch.setenv("CLUSTER_TRUST_OBSERVED_CONFIGMAP", OBSERVED_NAME)
    from base import portal
    monkeypatch.setattr(portal, "read_managers", lambda: [EMAIL])
    log = []
    monkeypatch.setattr(audit, "append_audit", lambda who, action, target: log.append((who, action, target)))
    monkeypatch.setattr(audit, "read_audit", list)
    nav_counts.reset()
    fake.audit = log
    return fake


@pytest.fixture
def client(world):
    return create_app(validate=False).test_client()


def headers(groups=GROUP, email=EMAIL):
    h = {"X-Auth-Request-Email": email}
    if groups is not None:
        h["X-Auth-Request-Groups"] = groups
    return h


def post(client, path, body, **header_kwargs):
    r = client.post(path, data=body, headers=headers(**header_kwargs), content_type="application/x-www-form-urlencoded")
    return r.status_code, r.get_data(as_text=True)


def get(client, path="/manage/identity?view=trust", **header_kwargs):
    r = client.get(path, headers=headers(**header_kwargs))
    return r.status_code, r.get_data(as_text=True)


def current_state():
    """The values the dialog would carry, computed the way the page does."""
    bindings, error = identity_service.list_bindings()
    from flask import Flask
    with Flask(__name__).test_request_context(headers=headers()):
        from base.portal import current_groups
        return cluster_trust.assess(bindings, error, current_groups(), EMAIL)


def apply_body(confirm=None, based_on=None, desired=None, reason=""):
    state = current_state()
    form = {"confirm": confirm if confirm is not None else state["confirm_text"],
            "based_on": based_on if based_on is not None else state["observed"]["hash"],
            "desired": desired if desired is not None else state["desired_hash"], "reason": reason}
    return "&".join(f"{k}={v.replace(' ', '+')}" for k, v in form.items())
