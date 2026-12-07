"""Runners tests: a Kubernetes fake with deployments and pods, and a manager-authenticated client."""

import copy

import pytest
from kubernetes.client.exceptions import ApiException

from base import layout
from base.services import kube, nav_counts, runners_api

EMAIL = "manager@example.test"
HEADERS = {"X-Auth-Request-Email": EMAIL}
LABEL = {"app.kubernetes.io/name": "forgejo-actions-runner"}
CONFIG = 'runner:\n  capacity: 2\n  labels:\n    - "ubuntu-latest:docker://node:20-bookworm"\n    - "docker"\n'


def make_pod(name, ready=True, phase="Running", restarts=0):
    return {"metadata": {"name": name, "labels": dict(LABEL), "creationTimestamp": "2026-12-06T10:00:00Z"},
            "spec": {"nodeName": "w1", "containers": [{"name": "runner", "image": "code.forgejo.org/forgejo/runner:13.2.2"},
                                                         {"name": "dind", "image": "docker:27-dind"}]},
            "status": {"phase": phase, "startTime": "2026-12-06T10:00:00Z",
                       "containerStatuses": [{"name": "runner", "ready": ready, "restartCount": restarts},
                                             {"name": "dind", "ready": ready, "restartCount": 0}]}}


class FakeRunnersKube:
    def __init__(self):
        self.deployments = [{"metadata": {"name": "forgejo-actions-runner"},
                             "spec": {"replicas": 2, "selector": {"matchLabels": dict(LABEL)},
                                      "template": {"spec": {"containers": [
                                          {"name": "runner", "image": "code.forgejo.org/forgejo/runner:13.2.2"}]}}},
                             "status": {"readyReplicas": 2}}]
        self.pods = [make_pod("forgejo-actions-runner-aaa-1"), make_pod("forgejo-actions-runner-aaa-2")]
        self.configmaps = {"forgejo-actions-runner-config": {"data": {"config.yaml": CONFIG}}}
        self.logs = {}
        self.scaled, self.deleted = [], []
        self.fail = {}  # method -> exception

    def _maybe(self, method):
        if method in self.fail:
            raise self.fail[method]

    def list_deployments(self, namespace, label_selector=None):
        self._maybe("list_deployments")
        return copy.deepcopy(self.deployments)

    def list_pods(self, namespace, label_selector=None):
        self._maybe("list_pods")
        return copy.deepcopy(self.pods)

    def get_configmap(self, namespace, name):
        self._maybe("get_configmap")
        return copy.deepcopy(self.configmaps.get(name))

    def scale_deployment(self, namespace, name, replicas):
        self._maybe("scale_deployment")
        self.scaled.append((name, replicas))
        self.deployments[0]["spec"]["replicas"] = replicas

    def delete_pod(self, namespace, name):
        self._maybe("delete_pod")
        self.deleted.append(name)
        return True

    def pod_log_tail(self, namespace, pod, container=None, tail_lines=500):
        self._maybe("pod_log_tail")
        return self.logs.get((pod, container), "")


def forbidden():
    return ApiException(status=403, reason="Forbidden")


@pytest.fixture(autouse=True)
def _fresh_counts():
    nav_counts.reset()
    yield
    nav_counts.reset()


@pytest.fixture
def fake(monkeypatch):
    k = FakeRunnersKube()
    monkeypatch.setattr(kube, "get_kube", lambda: k)
    # Forgejo's runner API unreadable by default: no token, which is the live situation.
    monkeypatch.setattr(runners_api, "list_runners", lambda: (None, "no Forgejo API token is configured for the portal"))
    monkeypatch.setattr(runners_api, "waiting_jobs", lambda: (None, "no Forgejo API token is configured for the portal"))
    return k


@pytest.fixture
def audit_log(monkeypatch):
    entries = []
    import base.views.runners as view
    monkeypatch.setattr(view.audit, "append_audit", lambda who, action, target: entries.append((who, action, target)))
    return entries


@pytest.fixture
def client(monkeypatch, fake):
    import base.portal
    import base.services.ciintegrations as cis
    from base.app import create_app

    monkeypatch.setattr(base.portal, "read_managers", lambda: [EMAIL])
    monkeypatch.setattr(cis, "list_ciintegrations", list)
    monkeypatch.setattr(layout, "github_app_configured", lambda: True)
    monkeypatch.setattr(layout, "app_installed_on", lambda org: True)
    from base.services import runners
    nav_counts.register_provider("runners", runners.nav_count)
    return create_app(validate=False).test_client()
