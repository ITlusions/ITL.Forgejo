"""Kubernetes access through the official client.

Services call `kube.get_kube()` at call time and use the returned `KubeClient`, so tests can
monkeypatch `get_kube` with a fake. Every method returns plain dicts exactly as the API server
sent them (typed client objects are bypassed with `_preload_content=False`), so timestamps keep
the `...Z` form kubectl showed and the service code stays dict based.
"""

import json
import threading

from kubernetes import client, config
from kubernetes.client.exceptions import ApiException

CI_GROUP = "ci.itl.io"
CI_VERSION = "v1alpha1"
CI_PLURAL = "ciintegrations"


class KubeConflict(Exception):
    """The object changed (or already exists) since it was read: HTTP 409."""


def _raw(response) -> dict:
    return json.loads(response.data)


def _creation_key(item: dict) -> str:
    return (item.get("metadata") or {}).get("creationTimestamp") or ""


class KubeClient:
    def __init__(self, api_client=None):
        self._api = api_client or client.ApiClient()
        self._core = client.CoreV1Api(self._api)
        self._batch = client.BatchV1Api(self._api)
        self._custom = client.CustomObjectsApi(self._api)
        self._apps = client.AppsV1Api(self._api)

    # -- custom objects (CIIntegration) --------------------------------------------------

    def get_custom_object(self, group, version, plural, namespace, name):
        try:
            return self._custom.get_namespaced_custom_object(group, version, namespace, plural, name)
        except ApiException as e:
            if e.status == 404:
                return None
            raise

    def list_custom_objects(self, group, version, plural, namespace) -> list:
        return self._custom.list_namespaced_custom_object(group, version, namespace, plural).get("items", [])

    def replace_custom_object(self, group, version, plural, namespace, name, body: dict) -> dict:
        try:
            return self._custom.replace_namespaced_custom_object(group, version, namespace, plural, name, body)
        except ApiException as e:
            if e.status == 409:
                raise KubeConflict(str(e)) from e
            raise

    def apply_custom_object(self, group, version, plural, namespace, name, body: dict) -> dict:
        """Create, or replace when it already exists. Not a merge patch: the receiver's role
        grants `update` on the CRD but not `patch`."""
        try:
            return self._custom.create_namespaced_custom_object(group, version, namespace, plural, body)
        except ApiException as e:
            if e.status != 409:
                raise
        current = self.get_custom_object(group, version, plural, namespace, name)
        if current is None:
            raise KubeConflict(f"{plural}/{name} vanished while applying")
        body = {**body, "metadata": {**body.get("metadata", {}),
                                     "resourceVersion": current["metadata"]["resourceVersion"]}}
        return self.replace_custom_object(group, version, plural, namespace, name, body)

    def create_custom_object(self, group, version, plural, namespace, body: dict) -> dict:
        """A plain create: an existing name raises KubeConflict instead of being replaced (immutable requests)."""
        try:
            return self._custom.create_namespaced_custom_object(group, version, namespace, plural, body)
        except ApiException as e:
            if e.status == 409:
                raise KubeConflict(str(e)) from e
            raise

    def patch_custom_object(self, group, version, plural, namespace, name, body: dict) -> dict:
        """JSON merge patch of the main resource (not its status)."""
        return self._custom.patch_namespaced_custom_object(
            group, version, namespace, plural, name, body, _content_type="application/merge-patch+json")

    # -- configmaps ----------------------------------------------------------------------

    def get_configmap(self, namespace, name):
        try:
            return _raw(self._core.read_namespaced_config_map(name, namespace, _preload_content=False))
        except ApiException as e:
            if e.status == 404:
                return None
            raise

    @staticmethod
    def _configmap_body(namespace, name, data, resource_version=None) -> dict:
        metadata = {"name": name, "namespace": namespace}
        if resource_version:
            metadata["resourceVersion"] = resource_version
        return {"apiVersion": "v1", "kind": "ConfigMap", "metadata": metadata, "data": data}

    def create_configmap(self, namespace, name, data: dict) -> None:
        try:
            self._core.create_namespaced_config_map(namespace, self._configmap_body(namespace, name, data))
        except ApiException as e:
            if e.status == 409:
                raise KubeConflict(str(e)) from e
            raise

    def apply_configmap(self, namespace, name, data: dict, resource_version=None) -> None:
        """With `resource_version` this is a conditional replace that raises KubeConflict when
        the ConfigMap moved on. Without it, create or unconditionally replace."""
        if resource_version:
            try:
                self._core.replace_namespaced_config_map(
                    name, namespace, self._configmap_body(namespace, name, data, resource_version))
            except ApiException as e:
                if e.status == 409:
                    raise KubeConflict(str(e)) from e
                raise
            return
        try:
            self.create_configmap(namespace, name, data)
        except KubeConflict:
            current = self.get_configmap(namespace, name)
            version = ((current or {}).get("metadata") or {}).get("resourceVersion")
            if version is None:
                raise
            self._core.replace_namespaced_config_map(
                name, namespace, self._configmap_body(namespace, name, data, version))

    # -- secrets -------------------------------------------------------------------------

    def apply_secret(self, namespace, name, body: dict) -> None:
        try:
            self._core.create_namespaced_secret(namespace, body)
        except ApiException as e:
            if e.status != 409:
                raise
            self._core.replace_namespaced_secret(name, namespace, body)

    def delete_secret(self, namespace, name) -> bool:
        """True if a Secret was deleted, False if there was none (`--ignore-not-found`)."""
        try:
            self._core.delete_namespaced_secret(name, namespace)
            return True
        except ApiException as e:
            if e.status == 404:
                return False
            raise

    # -- jobs and pods -------------------------------------------------------------------

    def get_job(self, namespace, name):
        try:
            return _raw(self._batch.read_namespaced_job(name, namespace, _preload_content=False))
        except ApiException as e:
            if e.status == 404:
                return None
            raise

    def list_jobs(self, namespace, label_selector=None) -> list:
        items = _raw(self._batch.list_namespaced_job(
            namespace, label_selector=label_selector, _preload_content=False)).get("items", [])
        return sorted(items, key=_creation_key)

    def delete_job(self, namespace, name) -> None:
        """Background propagation, like `kubectl delete job --wait=false`: pods go with the Job."""
        self._batch.delete_namespaced_job(name, namespace, propagation_policy="Background")

    def list_pods(self, namespace, label_selector=None) -> list:
        items = _raw(self._core.list_namespaced_pod(
            namespace, label_selector=label_selector, _preload_content=False)).get("items", [])
        return sorted(items, key=_creation_key)

    def pod_log_tail(self, namespace, pod, container=None, tail_lines=500) -> str:
        return self._core.read_namespaced_pod_log(
            pod, namespace, container=container or None, tail_lines=tail_lines)

    def delete_pod(self, namespace, name) -> bool:
        """True if the pod was deleted, False if it was already gone. A controller recreates it."""
        try:
            self._core.delete_namespaced_pod(name, namespace)
            return True
        except ApiException as e:
            if e.status == 404:
                return False
            raise

    # -- deployments (read, and scale only) ------------------------------------------------

    def list_deployments(self, namespace, label_selector=None) -> list:
        items = _raw(self._apps.list_namespaced_deployment(
            namespace, label_selector=label_selector, _preload_content=False)).get("items", [])
        return sorted(items, key=_creation_key)

    def scale_deployment(self, namespace, name, replicas: int) -> None:
        """Merge-patch the scale subresource: needs `patch` on `deployments/scale`, nothing broader."""
        self._apps.patch_namespaced_deployment_scale(
            name, namespace, {"spec": {"replicas": int(replicas)}}, _content_type="application/merge-patch+json")


_instance = None
_instance_lock = threading.Lock()


def get_kube() -> KubeClient:
    """Process-wide client: in-cluster config, falling back to the local kubeconfig for dev."""
    global _instance
    with _instance_lock:
        if _instance is None:
            try:
                config.load_incluster_config()
            except config.ConfigException:
                config.load_kube_config()
            _instance = KubeClient()
        return _instance
