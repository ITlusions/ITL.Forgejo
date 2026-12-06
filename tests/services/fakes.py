"""In-memory stand-in for base.services.kube.KubeClient (no cluster needed)."""

import copy

from base.services.kube import KubeConflict


class FakeKube:
    def __init__(self):
        self.custom = {}      # (namespace, name) -> CR dict
        self.configmaps = {}  # (namespace, name) -> ConfigMap dict
        self.secrets = {}     # (namespace, name) -> Secret dict
        self.jobs = {}        # (namespace, name) -> Job dict
        self.pods = []        # Pod dicts
        self.logs = {}        # pod name -> text, or an Exception to raise
        self.deleted_jobs = []
        self.fail_with = {}   # method name -> exception to raise
        self.conflicts_before_write = 0  # simulate that many concurrent writers
        self.calls = []
        self._version = 0

    def _maybe_fail(self, method):
        self.calls.append(method)
        if method in self.fail_with:
            raise self.fail_with[method]

    def _bump(self):
        self._version += 1
        return str(self._version)

    # custom objects
    def get_custom_object(self, group, version, plural, namespace, name):
        self._maybe_fail("get_custom_object")
        cr = self.custom.get((namespace, name))
        return copy.deepcopy(cr) if cr is not None else None

    def list_custom_objects(self, group, version, plural, namespace):
        self._maybe_fail("list_custom_objects")
        return [copy.deepcopy(cr) for (ns, _), cr in self.custom.items() if ns == namespace]

    def replace_custom_object(self, group, version, plural, namespace, name, body):
        self._maybe_fail("replace_custom_object")
        self.custom[(namespace, name)] = copy.deepcopy(body)

    def apply_custom_object(self, group, version, plural, namespace, name, body):
        self._maybe_fail("apply_custom_object")
        self.custom[(namespace, name)] = copy.deepcopy(body)

    # configmaps
    def get_configmap(self, namespace, name):
        self._maybe_fail("get_configmap")
        cm = self.configmaps.get((namespace, name))
        return copy.deepcopy(cm) if cm is not None else None

    def _store_configmap(self, namespace, name, data):
        self.configmaps[(namespace, name)] = {
            "metadata": {"name": name, "namespace": namespace, "resourceVersion": self._bump()},
            "data": dict(data),
        }

    def create_configmap(self, namespace, name, data):
        self._maybe_fail("create_configmap")
        if (namespace, name) in self.configmaps:
            raise KubeConflict("already exists")
        self._store_configmap(namespace, name, data)

    def apply_configmap(self, namespace, name, data, resource_version=None):
        self._maybe_fail("apply_configmap")
        current = self.configmaps.get((namespace, name))
        if resource_version is not None:
            if self.conflicts_before_write > 0:
                self.conflicts_before_write -= 1
                # Another writer got in first: bump the stored version and add its entry.
                self._store_configmap(namespace, name, current["data"])
                raise KubeConflict("the object has been modified")
            if current is None or current["metadata"]["resourceVersion"] != resource_version:
                raise KubeConflict("the object has been modified")
        self._store_configmap(namespace, name, data)

    # secrets
    def apply_secret(self, namespace, name, body):
        self._maybe_fail("apply_secret")
        self.secrets[(namespace, name)] = copy.deepcopy(body)

    def delete_secret(self, namespace, name):
        self._maybe_fail("delete_secret")
        return self.secrets.pop((namespace, name), None) is not None

    # jobs and pods
    def get_job(self, namespace, name):
        self._maybe_fail("get_job")
        job = self.jobs.get((namespace, name))
        return copy.deepcopy(job) if job is not None else None

    def list_jobs(self, namespace, label_selector=None):
        self._maybe_fail("list_jobs")
        key, _, value = (label_selector or "").partition("=")
        jobs = [j for (ns, _), j in self.jobs.items()
                if ns == namespace and (not key or j["metadata"].get("labels", {}).get(key) == value)]
        return sorted(copy.deepcopy(jobs), key=lambda j: j["metadata"].get("creationTimestamp", ""))

    def delete_job(self, namespace, name):
        self._maybe_fail("delete_job")
        self.deleted_jobs.append(name)
        self.jobs.pop((namespace, name), None)

    def list_pods(self, namespace, label_selector=None):
        self._maybe_fail("list_pods")
        key, _, value = (label_selector or "").partition("=")
        pods = [p for p in self.pods if not key or p["metadata"].get("labels", {}).get(key) == value]
        return sorted(copy.deepcopy(pods), key=lambda p: p["metadata"].get("creationTimestamp", ""))

    def pod_log_tail(self, namespace, pod, container=None, tail_lines=500):
        self._maybe_fail("pod_log_tail")
        result = self.logs.get(pod, "")
        if isinstance(result, Exception):
            raise result
        return result
