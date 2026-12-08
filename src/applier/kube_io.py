"""Kubernetes access for the applier, behind a small interface so the controller is testable with a fake.

Least privilege mirrors the Role in the chart: list/get/patch on clustertrustrequests and their /status, and create or
update on exactly one ConfigMap. Nothing here deletes anything or touches spec.
"""

from __future__ import annotations

from typing import Protocol

GROUP = "ci.itl.io"
VERSION = "v1alpha1"
PLURAL = "clustertrustrequests"


class KubeClient(Protocol):
    def list_requests(self) -> list[dict]: ...

    def get_request(self, name: str) -> dict: ...

    def patch_status(self, name: str, status: dict) -> dict:
        """Merge-patch the /status subresource. Top-level keys replace, so lists such as `nodes` go in whole."""
        ...

    def write_observed(self, data: dict[str, str]) -> None:
        """Create or update the observed ConfigMap with exactly this data."""
        ...


class RealKube:
    def __init__(self, namespace: str, observed_configmap: str):
        # Imported here so the pure parts of the package and the tests never need a cluster or the client library.
        from kubernetes import client, config

        try:
            config.load_incluster_config()
        except config.ConfigException:
            config.load_kube_config()
        self._namespace = namespace
        self._configmap = observed_configmap
        self._client = client
        self._custom = client.CustomObjectsApi()
        self._core = client.CoreV1Api()

    def list_requests(self) -> list[dict]:
        listing = self._custom.list_namespaced_custom_object(GROUP, VERSION, self._namespace, PLURAL)
        return list(listing.get("items", []))

    def get_request(self, name: str) -> dict:
        return self._custom.get_namespaced_custom_object(GROUP, VERSION, self._namespace, PLURAL, name)

    def patch_status(self, name: str, status: dict) -> dict:
        return self._custom.patch_namespaced_custom_object_status(
            GROUP, VERSION, self._namespace, PLURAL, name, {"status": status},
        )

    def write_observed(self, data: dict[str, str]) -> None:
        body = self._client.V1ConfigMap(
            metadata=self._client.V1ObjectMeta(name=self._configmap, namespace=self._namespace), data=data,
        )
        try:
            self._core.replace_namespaced_config_map(self._configmap, self._namespace, body)
        except self._client.ApiException as exc:
            if exc.status != 404:
                raise
            self._core.create_namespaced_config_map(self._namespace, body)
