"""Fakes for the applier tests: a talosctl runner backed by in-memory nodes and a dict-backed kube client."""

import copy
import json
from pathlib import Path

import yaml

from applier.controller import Config, Controller
from applier.talos import CommandResult, Talos

KEYCLOAK = "https://sts.itlusions.com/realms/itlusions"
GITHUB = "https://token.actions.githubusercontent.com"
SECRET = "SECRET-MARKER-etcd-encryption-key-0f9a"
NODES = ("10.0.0.1", "10.0.0.2")
HASH64 = "a" * 64


def live_configuration():
    return {
        "anonymous": {
            "conditions": [{"path": "/livez"}, {"path": "/readyz"}, {"path": "/healthz"}],
            "enabled": True,
        },
        "jwt": [{
            "claimMappings": {
                "groups": {"claim": "groups", "prefix": ""},
                "username": {"claim": "preferred_username", "prefix": ""},
            },
            "issuer": {"audiences": ["kubernetes-oidc"], "url": KEYCLOAK},
        }],
    }


def machine_config_output(configuration, with_secret=True):
    """Shaped like `talosctl get machineconfig -o yaml`: one mapping whose spec is a multi-document string."""
    docs = [
        f"version: v1alpha1\nmachine:\n  token: {SECRET}\ncluster:\n  secret: {SECRET}\n",
        f"apiVersion: v1alpha1\nkind: KubeEtcdEncryptionConfig\nsecretbox: {SECRET}\n",
        yaml.safe_dump({"apiVersion": "v1alpha1", "kind": "KubeAuthenticationConfig", "configuration": configuration}),
        f"apiVersion: v1alpha1\nkind: KubeServiceAccountConfig\nkey: {SECRET}\n",
    ]
    if not with_secret:
        docs = docs[2:3]
    return yaml.safe_dump({"node": "x", "metadata": {"id": "v1alpha1"}, "spec": "---\n".join(docs)})


class Crash(BaseException):
    """Simulates the applier process dying; BaseException so no handler in the code under test swallows it."""


class FakeTalos:
    """The talosctl runner. Patching REPLACES the configuration, like the community reports say Talos does."""

    def __init__(self, nodes=NODES):
        self.configs = {n: live_configuration() for n in nodes}
        self.ready = {n: True for n in nodes}
        self.sabotage_render = set()       # nodes that render without the GitHub issuer while it is configured
        self.fail_patch = set()            # nodes whose real patch exits non-zero
        self.fail_dry_run = set()
        self.fail_read = set()
        self.crash_after_real_patch = None  # 1-based count of real patches after which the process dies
        self.calls = []
        self.real_patches = 0
        self.leak_in_stderr = False

    def runner(self, args, timeout):
        self.calls.append(list(args))
        node = args[args.index("-n") + 1]
        if args[1] == "get" and args[2] == "machineconfig":
            if node in self.fail_read:
                return CommandResult(1, SECRET if self.leak_in_stderr else "", SECRET if self.leak_in_stderr else "boom")
            return CommandResult(0, machine_config_output(self.configs[node]), "")
        if args[1] == "patch":
            dry = "--dry-run" in args
            assert "--mode=no-reboot" in args
            if node in (self.fail_dry_run if dry else self.fail_patch):
                return CommandResult(1, SECRET, "rpc error: validation failed")
            if not dry:
                patch_arg = next(a for a in args if a.startswith("@"))
                patch = yaml.safe_load(Path(patch_arg[1:]).read_text(encoding="utf-8"))
                assert patch["kind"] == "KubeAuthenticationConfig"
                self.configs[node] = copy.deepcopy(patch["configuration"])
                self.real_patches += 1
                if self.crash_after_real_patch == self.real_patches:
                    raise Crash
            return CommandResult(0, f"preview {SECRET}", "")
        if args[1] == "read":
            config = copy.deepcopy(self.configs[node])
            if node in self.sabotage_render:
                config["jwt"] = [e for e in config.get("jwt", []) if e["issuer"]["url"] != GITHUB]
            return CommandResult(0, yaml.safe_dump({
                "apiVersion": "apiserver.config.k8s.io/v1beta1", "kind": "AuthenticationConfiguration", **config}), "")
        if args[1] == "get" and args[2] == "staticpodstatus":
            status = "True" if self.ready[node] else "False"
            return CommandResult(0, yaml.safe_dump({
                "metadata": {"id": "kube-system/kube-apiserver-x"},
                "spec": {"conditions": [{"type": "Ready", "status": status}]}}), "")
        raise AssertionError(f"unexpected talosctl call {args}")

    def patches(self):
        return [c for c in self.calls if c[1] == "patch" and "--dry-run" not in c]


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class FakeKube:
    def __init__(self):
        self.requests = {}
        self.observed = None
        self.status_writes = []
        self.observed_writes = []
        self.before_get = None  # hook run when the controller re-fetches a request

    def add(self, name, spec, status=None, created="2026-01-01T00:00:00Z", generation=1):
        self.requests[name] = {
            "metadata": {"name": name, "generation": generation, "creationTimestamp": created},
            "spec": spec, "status": status or {},
        }

    def list_requests(self):
        return copy.deepcopy(list(self.requests.values()))

    def get_request(self, name):
        if self.before_get:
            self.before_get(name)
        return copy.deepcopy(self.requests[name])

    def patch_status(self, name, status):
        self.status_writes.append((name, copy.deepcopy(status)))
        self.requests[name]["status"] = {**self.requests[name].get("status", {}), **copy.deepcopy(status)}
        return self.requests[name]

    def write_observed(self, data):
        self.observed = dict(data)
        self.observed_writes.append(dict(data))

    def status(self, name):
        return self.requests[name]["status"]

    def everything_written(self):
        return json.dumps([self.status_writes, self.observed_writes])


def valid_spec(**override):
    spec = {
        "issuer": GITHUB, "audiences": ["https://git.itlusions.com"], "repositories": ["ITlusions/repo-a", "ITlusions/repo-b"],
        "usernameExpression": "'gh:' + claims.repository", "requestedBy": "niels@itlusions.com",
    }
    spec.update(override)
    return spec


def build(mode="apply", fake_talos=None, kube=None, nodes=NODES):
    fake_talos = fake_talos or FakeTalos(nodes)
    kube = kube or FakeKube()
    clock = FakeClock()
    talos = Talos(fake_talos.runner, "talosctl", sleep=clock.sleep, clock=clock, poll_interval=5)
    config = Config(mode=mode, nodes=tuple(nodes), verify_timeout=60)
    controller = Controller(kube, talos, config, now=lambda: "2026-01-01T00:00:00Z")
    return controller, kube, fake_talos
