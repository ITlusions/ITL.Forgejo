"""The applier control loop: observe, plan, apply, with crash resume and rollback.

One run of this CronJob does one pass. Safety properties, each covered by a test:

* observe never touches a request; plan never patches a node.
* a request left in Applying by a crashed run is re-verified and either finished or rolled back; it is never
  applied again blindly, and no new request starts while one is Applying.
* status (including previousDocument, which resume and rollback depend on) is written before the first patch and
  after every step.
* cancel is honoured until the moment the request becomes Applying.
* nothing from the machine config except the KubeAuthenticationConfig document is ever held, logged or stored.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime

import yaml

from .kube_io import KubeClient
from .merge import (
    MergeError,
    canonical_json,
    configuration_hash,
    merge_configuration,
    prove_only_issuer_changed,
)
from .talos import Talos, TalosError
from .validate import (
    GITHUB_ISSUER,
    ValidatedRequest,
    ValidationError,
    check_fresh,
    validate_request,
)

log = logging.getLogger("applier")

MODES = ("observe", "plan", "apply")
OPEN_PHASES = (None, "", "Pending", "Validating", "Planned")
MAX_MESSAGE = 500


@dataclass(frozen=True)
class Config:
    mode: str = "observe"
    nodes: tuple[str, ...] = ()
    verify_timeout: float = 180.0
    allowed_issuers: frozenset[str] = frozenset({GITHUB_ISSUER})

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Config:
        env = os.environ if env is None else env
        mode = env.get("APPLIER_MODE", "observe").strip().lower()
        if mode not in MODES:
            # Fail safe: an unknown value must not be read as permission to change anything.
            log.warning("unknown APPLIER_MODE, falling back to observe")
            mode = "observe"
        nodes = tuple(n.strip() for n in env.get("TALOS_NODES", "").split(",") if n.strip())
        try:
            timeout = float(env.get("APPLIER_VERIFY_TIMEOUT_SECONDS", "180"))
        except ValueError:
            timeout = 180.0
        issuers = frozenset(i.strip() for i in env.get("APPLIER_ALLOWED_ISSUERS", GITHUB_ISSUER).split(",") if i.strip())
        return cls(mode=mode, nodes=nodes, verify_timeout=max(timeout, 1.0), allowed_issuers=issuers or frozenset({GITHUB_ISSUER}))


def utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class Observation:
    document: dict | None
    configuration: dict | None
    hash: str
    nodes: list[dict]

    @property
    def consistent(self) -> bool:
        return self.configuration is not None


class Status:
    """The status of one request, written through to the API after every change."""

    def __init__(self, kube: KubeClient, name: str, existing: dict | None):
        self._kube = kube
        self._name = name
        self.data: dict = dict(existing or {})

    def set(self, **fields: object) -> None:
        for key, value in fields.items():
            if isinstance(value, str) and key == "message":
                value = value[:MAX_MESSAGE]
            self.data[key] = value
        self._kube.patch_status(self._name, {k: v for k, v in self.data.items() if v is not None})

    def node(self, index: int, state: str, message: str = "") -> None:
        nodes = [dict(n) for n in self.data.get("nodes", [])]
        nodes[index] = {**nodes[index], "state": state, "message": message[:MAX_MESSAGE]}
        self.set(nodes=nodes)


class Controller:
    def __init__(self, kube: KubeClient, talos: Talos, config: Config, now: Callable[[], str] = utc_now):
        self._kube = kube
        self._talos = talos
        self._cfg = config
        self._now = now

    # ---- observe -------------------------------------------------------------------------------------------

    def observe(self) -> Observation:
        nodes: list[dict] = []
        configs: list[dict] = []
        document: dict | None = None
        for node in self._cfg.nodes:
            try:
                doc = self._talos.read_document(node)
                configs.append(doc["configuration"])
                document = document or doc
                nodes.append({"name": node, "ok": True, "message": ""})
            except TalosError as exc:
                nodes.append({"name": node, "ok": False, "message": str(exc)[:MAX_MESSAGE]})
        hashes = {configuration_hash(c) for c in configs}
        if configs and len(configs) == len(self._cfg.nodes) and len(hashes) == 1:
            observation = Observation(document, configs[0], hashes.pop(), nodes)
        else:
            if len(hashes) > 1:
                for entry in nodes:
                    if entry["ok"]:
                        entry["message"] = "configuration differs between nodes"
            # Fail closed: partial or disagreeing reads publish no document and no hash.
            observation = Observation(None, None, "", nodes)
        self._publish(observation)
        return observation

    def _publish(self, obs: Observation) -> None:
        self._kube.write_observed({
            "document": yaml.safe_dump(obs.document, sort_keys=False) if obs.document else "",
            "hash": obs.hash,
            "observedAt": self._now(),
            "mode": self._cfg.mode,
            "nodes": json.dumps(obs.nodes),
        })

    # ---- one run -------------------------------------------------------------------------------------------

    def run(self) -> int:
        obs = self.observe()
        if self._cfg.mode == "observe":
            return 0
        requests = self._kube.list_requests()
        applying = [r for r in requests if (r.get("status") or {}).get("phase") == "Applying"]
        if applying:
            if len(applying) > 1:
                log.error("more than one request is Applying, resuming only the first: %s", applying[0]["metadata"]["name"])
            if self._cfg.mode == "apply":
                self._resume(applying[0])
            return 0
        candidates = sorted(
            (r for r in requests if (r.get("status") or {}).get("phase") in OPEN_PHASES),
            key=lambda r: r["metadata"].get("creationTimestamp", ""),
        )
        may_apply = self._cfg.mode == "apply"
        for request in candidates:
            if self._process(request, obs, may_apply):
                may_apply = False  # single flight: at most one apply per run
        return 0

    # ---- planning ------------------------------------------------------------------------------------------

    def _process(self, request: dict, obs: Observation, may_apply: bool) -> bool:
        """Validate and plan one open request, apply it when allowed. Returns True when an apply was started."""
        name = request["metadata"]["name"]
        generation = request["metadata"].get("generation")
        status = Status(self._kube, name, request.get("status"))
        spec = request.get("spec")

        if isinstance(spec, dict) and spec.get("cancel") is True:
            self._finish(status, "Cancelled", "cancelled before it was applied", generation)
            return False
        try:
            validated = validate_request(spec, self._cfg.allowed_issuers)
        except ValidationError as exc:
            self._finish(status, "Rejected", "rejected: " + str(exc), generation)
            return False
        if not obs.consistent:
            status.set(phase="Pending", message="waiting: the live configuration could not be read consistently from every node",
                       observedGeneration=generation, mode=self._cfg.mode)
            return False
        try:
            check_fresh(validated, obs.hash)
            merged = merge_configuration(obs.configuration, validated)
        except ValidationError as exc:
            self._finish(status, "Rejected", "rejected: " + str(exc), generation)
            return False
        except MergeError as exc:
            self._finish(status, "Rejected", "rejected: " + str(exc), generation)
            return False

        already_planned = (
            status.data.get("phase") == "Planned" and status.data.get("observedGeneration") == generation
            and status.data.get("mode") == self._cfg.mode
        )
        if not already_planned or may_apply:
            status.set(phase="Validating", message="validating", observedGeneration=generation, mode=self._cfg.mode)
            nodes = [{"name": n, "state": "Pending", "message": ""} for n in self._cfg.nodes]
            status.set(nodes=nodes)
            for index, node in enumerate(self._cfg.nodes):
                try:
                    self._talos.patch(node, merged, dry_run=True)
                except TalosError as exc:
                    status.node(index, "Failed", str(exc))
                    self._finish(status, "Failed", f"dry-run failed on {node}", generation)
                    return False
                status.node(index, "DryRun")
            status.set(phase="Planned", message="planned: dry-run passed on every node", mode=self._cfg.mode)

        if not may_apply:
            return False
        # Re-read the request: a cancel that arrived while planning must win. This is the last moment it can.
        fresh = self._kube.get_request(name)
        if (fresh.get("spec") or {}).get("cancel") is True:
            self._finish(status, "Cancelled", "cancelled before it was applied", generation)
            return False
        self._apply(status, validated, obs, merged)
        return True

    # ---- applying ------------------------------------------------------------------------------------------

    def _apply(self, status: Status, request: ValidatedRequest, obs: Observation, merged: dict) -> None:
        previous_yaml = yaml.safe_dump(obs.document, sort_keys=False)
        status.set(
            phase="Applying", message="applying", startedAt=self._now(), finishedAt=None,
            previousDocument=previous_yaml,
            nodes=[{"name": n, "state": "Pending", "message": ""} for n in self._cfg.nodes],
        )
        touched: list[int] = []
        try:
            for index, node in enumerate(self._cfg.nodes):
                status.node(index, "Applying")
                touched.append(index)  # recorded first: a patch that errors may still have landed
                self._talos.patch(node, merged, dry_run=True)
                self._talos.patch(node, merged)
                self._talos.verify_node(node, merged, self._cfg.verify_timeout)
                status.node(index, "Verified")
        except TalosError as exc:
            log.error("apply failed on %s", self._cfg.nodes[touched[-1]])
            self._rollback(status, obs.configuration, touched, f"apply failed on {self._cfg.nodes[touched[-1]]}: {exc}")
            return
        status.set(phase="Applied", message="applied and verified on every node", finishedAt=self._now(),
                   appliedHash=configuration_hash(merged))

    def _rollback(self, status: Status, previous: dict, indexes: list[int], reason: str) -> None:
        all_restored = True
        for index in reversed(indexes):
            node = self._cfg.nodes[index]
            try:
                self._talos.restore(node, previous, self._cfg.verify_timeout)
                status.node(index, "RolledBack", "restored the previous document")
            except TalosError as exc:
                all_restored = False
                status.node(index, "Failed", f"rollback failed, manual restore needed: {exc}")
        if all_restored:
            status.set(phase="RolledBack", message=f"rolled back: {reason}", finishedAt=self._now())
        else:
            status.set(phase="Failed", message=f"rollback incomplete, restore previousDocument by hand: {reason}",
                       finishedAt=self._now())

    # ---- crash resume --------------------------------------------------------------------------------------

    def _resume(self, request: dict) -> None:
        """A previous run died mid-apply. Re-verify; finish only if every node is verifiably at the target."""
        name = request["metadata"]["name"]
        status = Status(self._kube, name, request.get("status"))
        try:
            previous_doc = yaml.safe_load(status.data.get("previousDocument") or "")
            previous = previous_doc["configuration"]
            if not isinstance(previous, dict):
                raise TypeError
        except (yaml.YAMLError, TypeError, KeyError):
            # Without previousDocument there is nothing safe to restore; a human must look at the nodes.
            status.set(phase="Failed", message="interrupted apply cannot be resumed: previousDocument is unreadable",
                       finishedAt=self._now())
            return
        all_indexes = list(range(len(self._cfg.nodes)))
        try:
            validated = validate_request(request.get("spec"), self._cfg.allowed_issuers)
            target = merge_configuration(previous, validated)
            prove_only_issuer_changed(previous, target, validated.issuer)
        except (ValidationError, MergeError) as exc:
            self._rollback(status, previous, all_indexes, f"interrupted apply, request no longer valid: {exc}")
            return

        target_text = canonical_json(target)
        at_target = True
        for node in self._cfg.nodes:
            try:
                at_target &= canonical_json(self._talos.read_document(node)["configuration"]) == target_text
            except TalosError:
                at_target = False
        if at_target:
            try:
                for index, node in enumerate(self._cfg.nodes):
                    self._talos.verify_node(node, target, self._cfg.verify_timeout)
                    status.node(index, "Verified")
            except TalosError as exc:
                self._rollback(status, previous, all_indexes, f"interrupted apply, verification failed: {exc}")
                return
            status.set(phase="Applied", message="applied and verified after resuming an interrupted run",
                       finishedAt=self._now(), appliedHash=configuration_hash(target))
            return
        self._rollback(status, previous, all_indexes, "interrupted apply, nodes were not all at the target")

    # ---- helpers -------------------------------------------------------------------------------------------

    def _finish(self, status: Status, phase: str, message: str, generation: object) -> None:
        status.set(phase=phase, message=message, observedGeneration=generation, mode=self._cfg.mode,
                   finishedAt=self._now())
