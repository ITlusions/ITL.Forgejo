"""ensure_gh(): the gh CLI is downloaded on first use instead of by an init container on every run.

Covers both scripts that carry it (the CIIntegration and the OrgRbac reconciler). The network and
the filesystem target are faked: the download is an in-memory tarball and GH_DIR is a temp folder.
"""

import builtins
import hashlib
import importlib.util
import io
import tarfile
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "charts" / "itl-forgejo" / "scripts"
CI_SCRIPT = SCRIPTS / "ci-integrations" / "crd-path" / "reconcile_ci_integrations.py"
RBAC_SCRIPT = SCRIPTS / "default-org-rbac" / "reconcile_org_rbac.py"
ENV = {
    "CR_NAMESPACE": "forgejo", "FORGEJO_NAMESPACE": "forgejo", "FORGEJO_RELEASE_NAME": "forgejo",
    "KEYCLOAK_NAMESPACE": "keycloak", "KEYCLOAK_CR_NAME": "kc", "KEYCLOAK_REALM": "realm",
    "KEYCLOAK_URL": "https://sts.example.test", "ADMIN_SECRET_NAME": "admin",
}
FAKE_GH = b"#!/bin/sh\necho fake gh\n"


def load(monkeypatch, script):
    for key, value in ENV.items():
        monkeypatch.setenv(key, value)
    real_open = builtins.open
    monkeypatch.setattr(builtins, "open", lambda path, *a, **k: io.StringIO("x")
                        if str(path).startswith("/var/run/secrets/") else real_open(path, *a, **k))
    spec = importlib.util.spec_from_file_location(f"ensure_gh_under_test_{script.stem}", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(builtins, "open", real_open)
    return module


def tarball(version):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        info = tarfile.TarInfo(f"gh_{version}_linux_amd64/bin/gh")
        info.size = len(FAKE_GH)
        archive.addfile(info, io.BytesIO(FAKE_GH))
    return buffer.getvalue()


@pytest.fixture(params=[CI_SCRIPT, RBAC_SCRIPT], ids=["ci-integration", "org-rbac"])
def mod(request, monkeypatch, tmp_path):
    module = load(monkeypatch, request.param)
    monkeypatch.setattr(module, "GH_DIR", str(tmp_path))
    monkeypatch.setattr(module.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(module.shutil, "which", lambda name: None)
    monkeypatch.setenv("PATH", "/usr/bin")
    return module


class Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def serve(mod, monkeypatch, data, fail_first=0):
    calls = []

    def urlopen(url, timeout=None):
        calls.append(url)
        if len(calls) <= fail_first:
            raise OSError("Could not resolve host")
        return Response(data)

    monkeypatch.setattr(mod.urllib.request, "urlopen", urlopen)
    return calls


def test_nothing_is_downloaded_when_gh_is_already_on_path(mod, monkeypatch):
    monkeypatch.setattr(mod.shutil, "which", lambda name: "/usr/bin/gh")
    calls = serve(mod, monkeypatch, b"")
    mod.ensure_gh()
    assert calls == []


def test_downloads_verifies_and_installs_the_pinned_release(mod, monkeypatch, tmp_path):
    data = tarball(mod.GH_VERSION)
    monkeypatch.setattr(mod, "GH_SHA256", hashlib.sha256(data).hexdigest())
    calls = serve(mod, monkeypatch, data)
    mod.ensure_gh()
    assert calls == [f"https://github.com/cli/cli/releases/download/v{mod.GH_VERSION}/gh_{mod.GH_VERSION}_linux_amd64.tar.gz"]
    installed = tmp_path / "gh"
    assert installed.read_bytes() == FAKE_GH
    if mod.os.name == "posix":  # Windows has no execute bit
        assert installed.stat().st_mode & 0o111
    assert mod.os.environ["PATH"].startswith(str(tmp_path))


def test_a_download_that_does_not_match_the_pinned_checksum_is_refused(mod, monkeypatch, tmp_path):
    serve(mod, monkeypatch, tarball(mod.GH_VERSION))  # real checksum differs from the pinned one
    with pytest.raises(RuntimeError, match="pinned checksum"):
        mod.ensure_gh()
    assert not (tmp_path / "gh").exists()


def test_transient_network_errors_are_retried(mod, monkeypatch, tmp_path):
    data = tarball(mod.GH_VERSION)
    monkeypatch.setattr(mod, "GH_SHA256", hashlib.sha256(data).hexdigest())
    calls = serve(mod, monkeypatch, data, fail_first=3)
    mod.ensure_gh()
    assert len(calls) == 4
    assert (tmp_path / "gh").exists()


def test_gives_up_with_a_clear_error_after_eight_failures(mod, monkeypatch):
    calls = serve(mod, monkeypatch, b"", fail_first=99)
    with pytest.raises(RuntimeError, match="could not download gh"):
        mod.ensure_gh()
    assert len(calls) == 8


def test_the_pinned_checksum_is_the_one_the_init_container_used(mod):
    assert mod.GH_VERSION == "2.63.0"
    assert mod.GH_SHA256 == "a3a8df5164693e81acf9000b63a2da1a8aca25e4d2c640c466bcedf22c83d5fb"
