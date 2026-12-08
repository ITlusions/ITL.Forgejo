"""Thin wrapper over the talosctl binary.

Two rules shape this module:

* `talosctl get machineconfig` prints the whole machine config, secrets included. The text is parsed in memory, the
  single KubeAuthenticationConfig document is kept, everything else is dropped, and no error message, log line or
  return value ever carries a fragment of the rest. Parser exceptions are therefore replaced, never chained, because
  a YAML error quotes the offending line.
* The binary is reached through an injectable runner so every path is testable without a node.

Formats seen against a real Talos v1.14.4 node (read only):
* `get machineconfig -o yaml` is ONE yaml mapping {node, metadata, spec}; `spec` is a string holding the multi
  document machine config (the first document has no `kind`, then one `kind:` document per feature).
* the KubeAuthenticationConfig document is {apiVersion: v1alpha1, kind, configuration: {anonymous, jwt}} where each
  jwt entry nests `issuer: {url, audiences}` and claimMappings use `claim`/`prefix` or `expression`.
* the rendered file /system/config/kubernetes/kube-apiserver/authentication-config.yaml is the configuration with
  `apiVersion: apiserver.config.k8s.io/v1beta1` and `kind: AuthenticationConfiguration` added by Talos.
"""

from __future__ import annotations

import re
import subprocess
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import yaml

from .merge import canonical_json, issuer_urls

RENDERED_PATH = "/system/config/kubernetes/kube-apiserver/authentication-config.yaml"
AUTH_KIND = "KubeAuthenticationConfig"
AUTH_API_VERSION = "v1alpha1"
APISERVER_POD_PREFIX = "kube-system/kube-apiserver-"
COMMAND_TIMEOUT_SECONDS = 60.0
MAX_DOCUMENT_BYTES = 256 * 1024
READY_CONSECUTIVE_POLLS = 2
POLL_INTERVAL_SECONDS = 5.0

_KIND_LINE_RE = re.compile(rf"(?m)^kind:\s*{AUTH_KIND}\s*$")
_DOC_SEPARATOR_RE = re.compile(r"(?m)^---[ \t]*$")
_NODE_RE = re.compile(r"[0-9A-Za-z.:-]{1,253}")


class TalosError(Exception):
    """A talosctl step failed. The message is safe to log and to store in a status."""


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: str
    stderr: str


Runner = Callable[[list[str], float], CommandResult]


def subprocess_runner(args: list[str], timeout: float) -> CommandResult:
    """Run without a shell; the talosconfig is picked up from TALOSCONFIG in the inherited environment."""
    try:
        done = subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=False, shell=False)
    except subprocess.TimeoutExpired:
        return CommandResult(124, "", "talosctl timed out")
    except OSError:
        return CommandResult(127, "", "talosctl could not be started")
    return CommandResult(done.returncode, done.stdout, done.stderr)


def _brief(text: str) -> str:
    """First stderr line, printable and short. Only used for commands whose stderr cannot hold config content."""
    first = (text.strip().splitlines() or [""])[0]
    return "".join(ch for ch in first if ch.isprintable())[:200]


def extract_auth_document(machine_config_output: str) -> dict:
    """Return the KubeAuthenticationConfig document from `get machineconfig -o yaml` output and nothing else."""
    try:
        outer = yaml.safe_load(machine_config_output)
        spec = outer.get("spec") if isinstance(outer, dict) else None
        if isinstance(spec, dict):
            chunks = [yaml.safe_dump(spec)]
        elif isinstance(spec, str):
            chunks = _DOC_SEPARATOR_RE.split(spec)
        else:
            raise TalosError("machine config output has no spec")
        matches = [chunk for chunk in chunks if _KIND_LINE_RE.search(chunk)]
        if len(matches) != 1:
            raise TalosError(f"expected exactly one {AUTH_KIND} document, found {len(matches)}")
        document = yaml.safe_load(matches[0])
    except yaml.YAMLError:
        # Deliberately no detail: PyYAML messages quote the offending line, which may be a secret.
        raise TalosError("machine config output is not parseable YAML") from None
    if not isinstance(document, dict) or document.get("kind") != AUTH_KIND:
        raise TalosError(f"the {AUTH_KIND} document is malformed")
    configuration = document.get("configuration")
    if not isinstance(configuration, dict):
        raise TalosError(f"the {AUTH_KIND} document has no configuration object")
    if len(canonical_json(document)) > MAX_DOCUMENT_BYTES:
        raise TalosError(f"the {AUTH_KIND} document is unreasonably large")
    return document


def build_patch(configuration: dict) -> str:
    """The patch document: the COMPLETE configuration, because Talos replaces rather than appends."""
    return yaml.safe_dump(
        {"apiVersion": AUTH_API_VERSION, "kind": AUTH_KIND, "configuration": configuration}, sort_keys=False,
    )


class Talos:
    def __init__(
        self, runner: Runner, binary: str = "talosctl", sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic, poll_interval: float = POLL_INTERVAL_SECONDS,
    ):
        self._run = runner
        self._binary = binary
        self._sleep = sleep
        self._clock = clock
        self._poll = poll_interval

    def _node_args(self, node: str, *words: str) -> list[str]:
        if not _NODE_RE.fullmatch(node) or node.startswith("-"):
            raise TalosError("invalid node address")
        # -e pins the endpoint to the node itself so the answer cannot come from a different control plane member.
        return [self._binary, *words, "-n", node, "-e", node]

    def read_document(self, node: str) -> dict:
        result = self._run(self._node_args(node, "get", "machineconfig", "-o", "yaml"), COMMAND_TIMEOUT_SECONDS)
        if result.returncode != 0:
            # No stderr here: this is the one command whose neighbours in the output are secret.
            raise TalosError(f"could not read the machine config (exit {result.returncode})")
        return extract_auth_document(result.stdout)

    def patch(self, node: str, configuration: dict, dry_run: bool = False) -> None:
        with tempfile.TemporaryDirectory(prefix="ctr-patch-") as workdir:
            patch_file = Path(workdir) / "patch.yaml"
            patch_file.write_text(build_patch(configuration), encoding="utf-8")
            args = self._node_args(node, "patch", "machineconfig", "--mode=no-reboot", "--patch", f"@{patch_file}")
            if dry_run:
                args.append("--dry-run")
            result = self._run(args, COMMAND_TIMEOUT_SECONDS)
        if result.returncode != 0:
            step = "dry-run" if dry_run else "patch"
            raise TalosError(f"{step} failed on {node} (exit {result.returncode}): {_brief(result.stderr)}")
        # stdout (the change preview) is dropped on purpose; it is a diff of the machine config.

    def read_rendered(self, node: str) -> dict:
        result = self._run(self._node_args(node, "read", RENDERED_PATH), COMMAND_TIMEOUT_SECONDS)
        if result.returncode != 0:
            raise TalosError(f"could not read the rendered authentication config (exit {result.returncode})")
        try:
            rendered = yaml.safe_load(result.stdout)
        except yaml.YAMLError:
            raise TalosError("the rendered authentication config is not valid YAML") from None
        if not isinstance(rendered, dict):
            raise TalosError("the rendered authentication config is not an object")
        return rendered

    def apiserver_ready(self, node: str) -> bool:
        result = self._run(self._node_args(node, "get", "staticpodstatus", "-o", "yaml"), COMMAND_TIMEOUT_SECONDS)
        if result.returncode != 0:
            return False
        try:
            for item in yaml.safe_load_all(result.stdout):
                pod = item.get("metadata", {}).get("id", "") if isinstance(item, dict) else ""
                if isinstance(pod, str) and pod.startswith(APISERVER_POD_PREFIX):
                    conditions = (item.get("spec") or {}).get("conditions") or []
                    return any(c.get("type") == "Ready" and str(c.get("status")) == "True" for c in conditions)
        except (yaml.YAMLError, AttributeError):
            return False
        return False

    def check_rendered(self, node: str, expected: dict) -> str | None:
        """None when the rendered file matches `expected` (a configuration), else a short reason."""
        try:
            rendered = self.read_rendered(node)
        except TalosError as exc:
            return str(exc)
        if sorted(issuer_urls(rendered)) != sorted(issuer_urls(expected)):
            return "rendered issuers differ from the expected set"
        if canonical_json(rendered.get("anonymous")) != canonical_json(expected.get("anonymous")):
            return "rendered anonymous block differs from the expected one"
        anonymous = expected.get("anonymous") or {}
        if anonymous.get("enabled"):
            paths = {c.get("path") for c in rendered["anonymous"].get("conditions", []) if isinstance(c, dict)}
            if not {"/livez", "/readyz", "/healthz"} <= paths:
                return "anonymous health paths are missing"
        return None

    def verify_node(self, node: str, expected: dict, timeout: float) -> None:
        """Wait until the node renders `expected` and kube-apiserver is Ready (twice in a row), within `timeout`.

        The rendered file is checked first because a pod can still report Ready from before the restart; Ready is
        then required on consecutive polls so one stale answer cannot pass.
        """
        deadline = self._clock() + timeout
        ready_polls = 0
        reason = "not checked yet"
        while True:
            mismatch = self.check_rendered(node, expected)
            if mismatch is not None:
                ready_polls, reason = 0, mismatch
            elif self.apiserver_ready(node):
                ready_polls += 1
                if ready_polls >= READY_CONSECUTIVE_POLLS:
                    return
                reason = "kube-apiserver ready, confirming"
            else:
                ready_polls, reason = 0, "kube-apiserver is not ready"
            if self._clock() >= deadline:
                raise TalosError(f"verification on {node} timed out: {reason}")
            self._sleep(self._poll)

    def restore(self, node: str, previous_configuration: dict, timeout: float) -> None:
        """Put the previous configuration back and verify it. Skips the patch when the node already has it."""
        try:
            current = canonical_json(self.read_document(node).get("configuration"))
        except TalosError:
            current = None
        if current != canonical_json(previous_configuration):
            self.patch(node, previous_configuration)
        self.verify_node(node, previous_configuration, timeout)
