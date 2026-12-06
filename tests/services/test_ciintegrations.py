from base.config.settings import CR_NAMESPACE as NS
from base.services import ciintegrations as ci


def _cr(name="site-ci", **spec):
    return {
        "apiVersion": "ci.itl.io/v1alpha1", "kind": "CIIntegration",
        "metadata": {"name": name, "namespace": NS, "creationTimestamp": "2026-01-02T03:04:05Z",
                     "resourceVersion": "7"},
        "spec": {"clientId": name, "org": "ITlusions", "repoName": "ITL.Website", **spec},
        "status": {"phase": "Ready", "audience": "aud", "message": "ok"},
    }


def test_list_flattens_fields_with_defaults(fake_kube):
    fake_kube.custom[(NS, "site-ci")] = _cr(repoNames=["a", "b"])
    (row,) = ci.list_ciintegrations()
    assert row["name"] == "site-ci" and row["namespace"] == NS
    assert row["age"] == "2026-01-02T03:04:05Z"
    assert row["repoNames"] == ["a", "b"] and row["accessLevel"] == "write"
    assert row["phase"] == "Ready" and row["lastReconcileTime"] == "" and row["deleteRequested"] is False


def test_list_error_is_empty(fake_kube):
    fake_kube.fail_with["list_custom_objects"] = RuntimeError("forbidden")
    assert ci.list_ciintegrations() == []


def test_list_other_namespace_excluded(fake_kube):
    fake_kube.custom[("other", "x")] = _cr("x")
    assert ci.list_ciintegrations() == []


def test_get_and_exists(fake_kube):
    fake_kube.custom[(NS, "site-ci")] = _cr()
    assert ci.get_ciintegration(NS, "site-ci")["spec"]["clientId"] == "site-ci"
    assert ci.get_ciintegration(NS, "nope") is None
    assert ci.ciintegration_exists("site-ci") and not ci.ciintegration_exists("nope")
    fake_kube.fail_with["get_custom_object"] = RuntimeError("x")
    assert ci.get_ciintegration(NS, "site-ci") is None and not ci.ciintegration_exists("site-ci")


def test_patch_sets_removes_and_strips_status(fake_kube):
    fake_kube.custom[(NS, "site-ci")] = _cr(teamName="old", repoName="r")
    ci.patch_ciintegration_spec(NS, "site-ci", {"teamName": "new", "repoName": None, "scope": "s"})
    stored = fake_kube.custom[(NS, "site-ci")]
    assert stored["spec"]["teamName"] == "new" and stored["spec"]["scope"] == "s"
    assert "repoName" not in stored["spec"] and "status" not in stored
    assert stored["metadata"]["resourceVersion"] == "7"  # replace is conditional on what was read


def test_patch_missing_raises(fake_kube):
    try:
        ci.patch_ciintegration_spec(NS, "nope", {"a": 1})
    except RuntimeError as e:
        assert "not found" in str(e)
    else:
        raise AssertionError("expected RuntimeError")


def test_request_deletion_sets_annotations(fake_kube):
    fake_kube.custom[(NS, "site-ci")] = _cr()
    ci.request_ci_deletion(NS, "site-ci", "alice")
    ann = fake_kube.custom[(NS, "site-ci")]["metadata"]["annotations"]
    assert ann[ci.DELETE_ANNOTATION] == "true"
    assert ann["ci.itl.io/delete-requested-by"] == "alice"
    assert ann["ci.itl.io/delete-requested-at"].endswith("+00:00")
    assert "status" not in fake_kube.custom[(NS, "site-ci")]
    assert ci.list_ciintegrations()[0]["deleteRequested"] is True


def test_create_manifest(fake_kube):
    ci.create_ciintegration("itl-website-ci", "itl-website-ci-bot", "ITlusions", "ITL.Website")
    cr = fake_kube.custom[(NS, "itl-website-ci")]
    assert cr["apiVersion"] == "ci.itl.io/v1alpha1" and cr["kind"] == "CIIntegration"
    assert cr["spec"]["clientId"] == "itl-website-ci"
    assert cr["spec"]["forgejoUsername"] == "itl-website-ci-bot"
    assert cr["spec"]["repoOrg"] == "ITlusions" and cr["spec"]["repoName"] == "ITL.Website"
    assert cr["spec"]["repoProvider"] == "github"

def test_create_ciintegration_sets_configure_github_when_enabled(fake_kube, monkeypatch):
    from base.services import ciintegrations

    monkeypatch.setattr(ciintegrations, "DEFAULT_CONFIGURE_GITHUB", True)
    ciintegrations.create_ciintegration("itl-x-ci", "itl-x-ci-bot", "ITlusions", "ITL.X")
    created = fake_kube.custom[("forgejo", "itl-x-ci")]
    assert created["spec"]["configureGithub"] is True


def test_create_ciintegration_leaves_configure_github_off_by_default(fake_kube):
    from base.services import ciintegrations

    ciintegrations.create_ciintegration("itl-y-ci", "itl-y-ci-bot", "ITlusions", "ITL.Y")
    created = fake_kube.custom[("forgejo", "itl-y-ci")]
    assert "configureGithub" not in created["spec"]

