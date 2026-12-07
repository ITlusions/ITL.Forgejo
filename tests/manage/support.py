"""Harness for the manage area: one fake world installed on the services, a request driven through the Flask
test client, and the result compared with the stored reference."""

import json
from datetime import UTC, datetime

from snapshots import Snapshots

snap = Snapshots("manage")

IDENTITY = "manager@example.test"
FROZEN_NOW = datetime(2026, 12, 6, 4, 0, 0, tzinfo=UTC)
DELETE_ANNOTATION = "ci.itl.io/delete-requested"


class FrozenDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return FROZEN_NOW if tz is None else FROZEN_NOW.astimezone(tz)


def make_cr(name, *, ns="forgejo", created="2026-12-05T10:00:00Z", repo_name="", repo_names=None,
            strategy="github-oidc", phase="Ready", audience="u:25:abc", read_audience="", message="",
            reconciled="2026-12-06T03:30:09+00:00", access="write", provider="github", repo_org="ITlusions",
            annotations=None, team="ci-publishers", scope="write:package", configure_github=True,
            configure_forgejo=False, skip_read=False):
    spec = {"clientId": name, "org": "ITlusions", "repoProvider": provider, "repoOrg": repo_org,
            "authStrategy": strategy, "teamName": team, "accessLevel": access, "scope": scope,
            "forgejoUsername": f"{name}-bot", "configureGithub": configure_github,
            "configureForgejo": configure_forgejo, "skipReadAccess": skip_read}
    if repo_name:
        spec["repoName"] = repo_name
    if repo_names:
        spec["repoNames"] = repo_names
    status = {"phase": phase, "audience": audience, "message": message, "lastReconcileTime": reconciled}
    if read_audience:
        status["readAudience"] = read_audience
    metadata = {"namespace": ns, "name": name, "creationTimestamp": created}
    if annotations:
        metadata["annotations"] = annotations
    return {"metadata": metadata, "spec": spec, "status": status}


def summarize(cr):
    meta, spec, status = cr["metadata"], cr["spec"], cr["status"]
    return {
        "namespace": meta["namespace"], "name": meta["name"], "age": meta["creationTimestamp"],
        "clientId": spec["clientId"], "org": spec["org"], "repoProvider": spec["repoProvider"],
        "repoOrg": spec["repoOrg"], "repoName": spec.get("repoName", ""), "repoNames": spec.get("repoNames") or [],
        "deleteRequested": (meta.get("annotations") or {}).get(DELETE_ANNOTATION) == "true",
        "authStrategy": spec["authStrategy"], "teamName": spec["teamName"], "accessLevel": spec["accessLevel"],
        "scope": spec["scope"], "phase": status["phase"], "audience": status["audience"],
        "lastReconcileTime": status["lastReconcileTime"], "message": status["message"],
    }


class World:
    """Every external lookup and side effect, with a call log per request."""

    def __init__(self):
        self.crs = []
        self.runs = []
        self.managers = [IDENTITY]
        self.app_configured = True
        self.credentials = {"slug": "itl-ci-onboarding", "app_id": "6078637"}
        self.installed = {}  # org -> True / False / None
        self.org_ids = {}
        self.repos = {}  # org -> list of repo names
        self.orgs = {"ITlusions"}
        self.patch_error = None
        self.delete_error = None
        self.provision = {}  # "org/repo" -> (created, message) or an Exception
        self.log = []  # (side-effect, args) in call order, reset per request

    def _crs(self):
        return {(c["metadata"]["namespace"], c["metadata"]["name"]): c for c in self.crs}

    def functions(self):
        world = self

        def get_ciintegration(ns, name):
            return world._crs().get((ns, name))

        def patch(ns, name, updates):
            world.log.append(("patch", ns, name, dict(updates)))
            if world.patch_error:
                raise RuntimeError(world.patch_error)

        def delete(ns, name, who):
            world.log.append(("delete", ns, name, who))
            if world.delete_error:
                raise RuntimeError(world.delete_error)

        def provision_repo(org, repo):
            outcome = world.provision.get(f"{org}/{repo}", (True, f"created {repo}-ci"))
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        return {
            "list_ciintegrations": lambda: [summarize(c) for c in world.crs],
            "get_ciintegration": get_ciintegration,
            "patch_ciintegration_spec": patch,
            "request_ci_deletion": delete,
            "list_recent_reconciler_runs": lambda limit=10: list(world.runs)[:limit],
            "github_app_configured": lambda: world.app_configured,
            "read_credential": lambda key: world.credentials.get(key),
            "app_installed_on": lambda org: world.installed.get(org),
            "resolve_org_ids": lambda orgs: {o: world.org_ids[o] for o in orgs if o in world.org_ids},
            "list_installation_repos": lambda org: list(world.repos.get(org, [])),
            "provision_repo": provision_repo,
            "read_managers": lambda: list(world.managers),
            "append_audit": lambda who, action, target: world.log.append(("audit", who, action, target)),
        }

    def install(self, monkeypatch):
        fns = self.functions()
        from base import layout, portal
        from base.services import (
            audit,
            ciintegrations,
            credentials,
            github,
            managers,
            runs,
        )
        from base.views import dashboard, overview, reprovision
        targets = {
            ciintegrations: ["list_ciintegrations", "get_ciintegration", "patch_ciintegration_spec", "request_ci_deletion"],
            runs: ["list_recent_reconciler_runs"],
            credentials: ["github_app_configured", "read_credential"],
            github: ["resolve_org_ids", "list_installation_repos", "provision_repo", "read_credential", "github_app_configured"],
            managers: ["read_managers"],
            audit: ["append_audit"],
            layout: ["github_app_configured", "app_installed_on", "resolve_org_ids"],
            portal: ["read_managers"],
        }
        for module, names in targets.items():
            for name in names:
                monkeypatch.setattr(module, name, fns[name])
        for module in (layout, portal, overview, reprovision):
            monkeypatch.setattr(module, "ALLOWED_ORGS", self.orgs)
        # The repo pickers ask GitHub through the App. Unreachable GitHub (None) is what the stored pages were made
        # with; left unstubbed the result depended on the network and on a time-based cache, so CI flapped.
        from base.services import org_repos
        from base.services import reprovision as reprovision_service
        monkeypatch.setattr(org_repos, "list_org_repos", lambda org: None)
        monkeypatch.setattr(reprovision_service, "list_org_repos", lambda org: None)
        monkeypatch.setattr(layout, "datetime", FrozenDatetime)
        monkeypatch.setattr(dashboard, "datetime", FrozenDatetime)


def run_new(world, client, method, path, body=b"", identity=IDENTITY):
    world.log.clear()
    headers = {"X-Auth-Request-Email": identity} if identity else {}
    if method == "GET":
        response = client.get(path, headers=headers)
    else:
        response = client.post(path, data=body, headers=headers, content_type="application/x-www-form-urlencoded")
    return (response.status_code, response.get_data(as_text=True)), list(world.log)


def _entities(text):
    """Jinja and html.escape spell the same quote characters differently."""
    return text.replace("&#34;", "&quot;").replace("&#39;", "&#x27;")


def assert_matches_reference(world, client, method, path, body=b"", identity=IDENTITY):
    """Same status, same HTML and the same side effects (patches, audit entries) as the stored reference."""
    (status, page), log = run_new(world, client, method, path, body, identity)
    snap.check(status)
    snap.check(_entities(page), html=True)
    snap.check(json.loads(json.dumps(log)))
    return page, log
