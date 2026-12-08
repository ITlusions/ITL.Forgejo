"""The gate, the diff, freshness, cancel rules, audit entries, the request payload and leak checks."""

from datetime import timedelta

import pytest

from base.services import cluster_trust as ct
from clustertrust.fakes import (
    EMAIL,
    GITHUB,
    GROUP,
    KEYCLOAK,
    LIVE_CONFIGURATION,
    NOW,
    SECRET_MARKER,
    apply_body,
    current_state,
    get,
    observed_configmap,
    post,
    request_object,
)

APPLY = "/manage/identity/trust/apply"
CANCEL = "/manage/identity/trust/cancel"


# -- audiences after a rotation ------------------------------------------------------------------------------------


def _member(audience, read, previous=()):
    return {"issuer": ct.GITHUB_ISSUER, "deleting": False, "audience": audience, "read_audience": read,
            "repo_org": "ITlusions", "repos": ["a"], "org_wide": False,
            "audience_details": {"previous": [{"key": "write", "value": p, "retire_after": ""} for p in previous]}}


def test_a_previous_audience_stays_trusted_until_it_retires():
    fields = ct.desired_fields([_member("u:1:new", "u:1:read", previous=["u:1:old"])])
    assert fields["audiences"] == ["u:1:new", "u:1:old", "u:1:read"]


def test_a_binding_without_audience_details_still_works():
    plain = {k: v for k, v in _member("u:1:a", "u:1:b").items() if k != "audience_details"}
    assert ct.desired_fields([plain])["audiences"] == ["u:1:a", "u:1:b"]


# -- gate matrix ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("groups,expected", [
    (GROUP, True), (f"/{GROUP}", True), (f"other, /{GROUP} ,x", True),
    (None, False), ("", False), ("other,else", False), (GROUP.upper(), False), (f"//{GROUP}", False),
    (f"{GROUP}x", False), (f" {GROUP.upper()}", False),
])
def test_gate_matrix_on_apply(client, world, groups, expected):
    code, _ = post(client, APPLY, apply_body(), groups=groups)
    assert (len(world.created) == 1) is expected
    if not expected:
        assert code == 403 and not world.created
        assert world.audit[-1][1] == "Refused cluster trust change" and "groups matched no" in world.audit[-1][2]


def test_empty_required_group_fails_closed(client, world, monkeypatch):
    monkeypatch.setenv("CLUSTER_TRUST_REQUIRED_GROUP", "")
    for groups in ("", "/", "anything", GROUP):
        code, _ = post(client, APPLY, "confirm=APPLY+4", groups=groups)
        assert code == 403
    assert not world.created and all("no-required-group" in e[2] for e in world.audit)


def test_disabled_feature_refuses_even_for_a_member(client, world, monkeypatch):
    monkeypatch.setenv("CLUSTER_TRUST_ENABLED", "false")
    code, _ = post(client, APPLY, "confirm=APPLY+4")
    assert code == 403 and not world.created and "disabled" in world.audit[-1][2]
    code, _ = post(client, CANCEL, "name=ctr-20261207110000-abcdef12")
    assert code == 403 and not world.patched


def test_non_manager_is_refused_and_audited(client, world, monkeypatch):
    from base import portal
    monkeypatch.setattr(portal, "read_managers", lambda: ["someone@else.test"])
    code, _ = post(client, APPLY, apply_body())
    assert code == 403 and not world.created and "not a manager" in world.audit[-1][2]


def test_no_identity_header_is_refused(client, world):
    r = client.post(APPLY, data="confirm=x", headers={"X-Auth-Request-Groups": GROUP})
    assert r.status_code == 403 and not world.created


def test_current_groups_parsing(world):
    from flask import Flask

    from base.portal import current_groups
    with Flask(__name__).test_request_context(headers={"X-Auth-Request-Groups": " /a , b,,/c,//d, "}):
        assert current_groups() == frozenset({"a", "b", "c", "/d"})
    with Flask(__name__).test_request_context():
        assert current_groups() == frozenset()


def test_cross_site_post_is_refused(client, world):
    for extra in ({"Sec-Fetch-Site": "cross-site"}, {"Origin": "https://evil.example"}, {"Origin": "null"}):
        r = client.post(APPLY, data=apply_body(), headers={"X-Auth-Request-Email": EMAIL, "X-Auth-Request-Groups": GROUP,
                                                           **extra}, content_type="application/x-www-form-urlencoded")
        assert r.status_code == 403
    assert not world.created
    r = client.post(APPLY, data=apply_body(), headers={"X-Auth-Request-Email": EMAIL, "X-Auth-Request-Groups": GROUP,
                                                       "Origin": "https://control.git.itlusions.com"},
                    content_type="application/x-www-form-urlencoded")
    assert r.status_code == 200 and len(world.created) == 1


# -- diff ----------------------------------------------------------------------------------------------------------


def test_only_the_github_entry_differs(world):
    state = current_state()
    diff = state["diff"]
    assert diff["changed"] and diff["only_github_differs"] and diff["github_state"] == "absent"
    merged = diff["merged"]
    assert merged["anonymous"] == LIVE_CONFIGURATION["anonymous"]
    assert merged["jwt"][0] == LIVE_CONFIGURATION["jwt"][0]
    assert [e["issuer"]["url"] for e in merged["jwt"]] == [KEYCLOAK, GITHUB]
    added = [line for line in diff["lines"] if line.startswith("+") and not line.startswith("+++")]
    removed = [line for line in diff["lines"] if line.startswith("-") and not line.startswith("---")]
    assert added and not removed
    assert not any(KEYCLOAK in line or "anonymous" in line for line in added)
    entry = merged["jwt"][1]
    assert entry["issuer"]["audiences"] == ["u:1:abc", "u:1:def", "u:2:abc", "u:2:def"]
    assert entry["claimMappings"]["username"]["expression"] == "'gh:' + claims.repository"
    assert "'ITlusions/ITL.CLI', 'ITlusions/a', 'ITlusions/b'" in entry["claimValidationRules"][0]["expression"]
    assert any("Keycloak" not in u and KEYCLOAK in u for u in diff["untouched"]) and "anonymous block" in diff["untouched"]


def test_existing_github_entry_is_replaced_not_duplicated(world):
    entry = current_state()["entry"]
    stale = {**entry, "issuer": {"url": GITHUB, "audiences": ["old"]}}
    cfg = {**LIVE_CONFIGURATION, "jwt": LIVE_CONFIGURATION["jwt"] + [stale]}
    diff = ct.compute_diff(cfg, entry)
    assert diff["github_state"] == "different" and diff["only_github_differs"]
    assert [e["issuer"]["url"] for e in diff["merged"]["jwt"]] == [KEYCLOAK, GITHUB]
    assert any(line.startswith("-") and "old" in line for line in diff["lines"])
    same = ct.compute_diff(ct.merge_entry(LIVE_CONFIGURATION, entry), entry)
    assert not same["changed"] and same["github_state"] == "same"


def test_no_change_disables_apply(world):
    merged = current_state()["diff"]["merged"]
    world.configmaps["rel-cluster-trust-observed"] = observed_configmap(merged)
    state = current_state()
    assert not state["can_apply"] and "no change" in state["block_reason"]


def test_org_wide_github_binding_blocks(world):
    from clustertrust.fakes import binding_cr
    world.crs.append(binding_cr("wide-ci"))
    state = current_state()
    assert not state["can_apply"] and "org-wide" in state["block_reason"]


# -- freshness and unknown state ------------------------------------------------------------------------------------


def test_stale_observed_state_blocks_apply(client, world):
    world.configmaps["rel-cluster-trust-observed"] = observed_configmap(observed_at=NOW - timedelta(minutes=16))
    state = current_state()
    assert state["observed"]["state"] == "ok" and not state["observed"]["fresh"] and not state["can_apply"]
    assert "stale" in state["block_reason"]
    _, page = get(client)
    assert "Disabled:" in page and "stale" in page
    _code, _ = post(client, APPLY, "confirm=APPLY+4")
    assert not world.created
    world.configmaps["rel-cluster-trust-observed"] = observed_configmap(observed_at=NOW - timedelta(minutes=14))
    assert current_state()["can_apply"]


@pytest.mark.parametrize("breakage", ["missing", "unreadable", "hash", "garbage", "incomplete"])
def test_unknown_live_state_is_never_applied(client, world, breakage):
    cm = world.configmaps["rel-cluster-trust-observed"]
    if breakage == "missing":
        world.configmaps.clear()
    elif breakage == "unreadable":
        world.fail_configmap = True
    elif breakage == "hash":
        world.configmaps["rel-cluster-trust-observed"] = observed_configmap(hash_override="0" * 64)
    elif breakage == "garbage":
        cm["data"]["document"] = "just: [a string"
    else:
        del cm["data"]["observedAt"]
    state = current_state()
    assert state["observed"]["state"] == "unknown" and state["diff"] is None and not state["can_apply"]
    _, page = get(client)
    assert "Live state unknown" in page and "Disabled:" in page
    if breakage == "missing":
        assert "applier has not reported yet" in page


def test_future_dated_report_is_not_fresh(world):
    world.configmaps["rel-cluster-trust-observed"] = observed_configmap(observed_at=NOW + timedelta(minutes=10))
    assert not current_state()["observed"]["fresh"]


# -- the apply flow and the request payload -------------------------------------------------------------------------


def test_request_payload_matches_the_contract_exactly(client, world):
    code, page = post(client, APPLY, apply_body(reason="roll out"))
    assert code == 200 and len(world.created) == 1
    body = world.created[0]
    spec = body["spec"]
    assert body["apiVersion"] == "ci.itl.io/v1alpha1" and body["kind"] == "ClusterTrustRequest"
    assert body["metadata"]["namespace"] == "forgejo"
    assert body["metadata"]["name"].startswith("ctr-20261207120000-") and len(body["metadata"]["name"]) == len("ctr-20261207120000-abcdef12")
    assert spec == {
        "issuer": GITHUB, "audiences": ["u:1:abc", "u:1:def", "u:2:abc", "u:2:def"],
        "repositories": ["ITlusions/ITL.CLI", "ITlusions/a", "ITlusions/b"], "usernameExpression": "'gh:' + claims.repository",
        "requestedBy": EMAIL, "reason": "roll out", "basedOnHash": ct.canonical_hash(LIVE_CONFIGURATION), "cancel": False}
    assert body["metadata"]["name"] in page
    assert world.audit[-1] == (EMAIL, "Requested cluster trust apply", f"{body['metadata']['name']}: groups matched yes")


def test_reason_is_optional_and_capped(world):
    fields = current_state()["fields"]
    assert "reason" not in ct.request_spec(fields, EMAIL, "  ", "h")
    assert len(ct.request_spec(fields, EMAIL, "x" * 900, "h")["reason"]) == 500
    assert "basedOnHash" not in ct.request_spec(fields, EMAIL, "", "")


@pytest.mark.parametrize("kwargs", [{"confirm": "APPLY"}, {"confirm": "apply 4"}, {"confirm": "APPLY 3"}, {"confirm": ""},
                                    {"based_on": "f" * 64}, {"desired": "0" * 64}])
def test_confirmation_and_stale_form_are_enforced(client, world, kwargs):
    _code, page = post(client, APPLY, apply_body(**kwargs))
    assert not world.created and "Nothing" in page or "nothing" in page
    assert world.audit[-1][1] == "Refused cluster trust change" and "groups matched yes" in world.audit[-1][2]


def test_in_flight_request_blocks_a_second_one(client, world):
    world.requests.append(request_object("ctr-20261207110000-aaaaaaaa", phase="Validating"))
    _code, page = post(client, APPLY, apply_body())
    assert not world.created and "still Validating" in page
    world.requests[0]["spec"]["cancel"] = True  # a cancelled request no longer blocks
    assert current_state()["can_apply"]


def test_duplicate_create_is_reported(client, world, monkeypatch):
    post(client, APPLY, apply_body())
    world.requests.clear()
    world.requests.append({"metadata": {"name": world.created[0]["metadata"]["name"]}, "spec": {}, "status": {"phase": "Applied"}})
    code, _page = post(client, APPLY, apply_body())
    assert code == 200 and len(world.created) == 1


def test_non_email_identity_cannot_request(world):
    from flask import Flask

    from base.portal import current_groups
    from base.services import identity as svc
    bindings, error = svc.list_bindings()
    with Flask(__name__).test_request_context(headers={"X-Auth-Request-Groups": GROUP}):
        state = ct.assess(bindings, error, current_groups(), "plainuser")
    assert not state["can_apply"] and "email" in state["block_reason"]


# -- the page ---------------------------------------------------------------------------------------------------------


def test_page_for_member_has_enabled_apply_and_confirm(client):
    code, page = get(client)
    assert code == 200 and 'data-open="apply-trust"' in page and "Disabled:" not in page
    assert 'data-confirm="APPLY 4"' in page and 'name="based_on"' in page
    assert "never holds Talos credentials" in page and "only previews" in page


def test_page_for_manager_without_group_is_read_only_with_reason(client):
    code, page = get(client, groups="nobody")
    assert code == 200 and "Disabled:" in page and "not a member" in page
    assert 'data-open="apply-trust"' not in page and "/manage/identity/trust/apply" not in page
    assert "+ - issuer" in page.replace("&#39;", "'") or "GitHub issuer entry would be added" in page


def test_page_disabled_feature_reason(client, monkeypatch):
    monkeypatch.setenv("CLUSTER_TRUST_ENABLED", "false")
    _, page = get(client)
    assert "Disabled:" in page and "CLUSTER_TRUST_ENABLED" in page and 'data-open="apply-trust"' not in page


def test_history_shows_phase_nodes_and_messages(client, world):
    r = request_object("ctr-20261207110000-aaaaaaaa", phase="RolledBack")
    r["status"] = {"phase": "RolledBack", "message": "kube-apiserver did not come back", "mode": "apply",
                   "nodes": [{"name": "itl-cp01", "state": "RolledBack", "message": "restored"}]}
    world.requests.append(r)
    _, page = get(client)
    assert "RolledBack" in page and "kube-apiserver did not come back" in page and "itl-cp01: RolledBack" in page


def test_unreadable_history_is_unknown_not_empty(client, world, monkeypatch):
    monkeypatch.setattr(world, "list_custom_objects", lambda _g, _v, plural, _n: (_ for _ in ()).throw(RuntimeError("x"))
                        if plural == "clustertrustrequests" else world.crs)
    _, page = get(client)
    assert "unknown, not empty" in page and "No requests yet" not in page


# -- cancel -----------------------------------------------------------------------------------------------------------


NAME = "ctr-20261207110000-aaaaaaaa"


@pytest.mark.parametrize("phase,allowed", [("", True), ("Pending", True), ("Validating", True), ("Planned", True),
                                           ("Applying", False), ("Applied", False), ("Failed", False), ("Rejected", False),
                                           ("Cancelled", False), ("RolledBack", False)])
def test_cancel_rules(client, world, phase, allowed):
    world.requests.append(request_object(NAME, phase=phase))
    code, page = post(client, CANCEL, f"name={NAME}")
    assert code == 200
    if allowed:
        assert world.patched == [(NAME, {"spec": {"cancel": True}})]
        assert world.audit[-1] == (EMAIL, "Cancelled cluster trust request", f"{NAME}: groups matched yes")
    else:
        assert not world.patched and "Nothing cancelled" in page
        assert world.audit[-1][1] == "Refused cluster trust change"


def test_cancel_unknown_or_malformed_name(client, world):
    for name in ("nope", "ctr-20261207110000-aaaaaaaa", "../etc"):
        post(client, CANCEL, f"name={name}")
    assert not world.patched


def test_cancel_needs_the_group(client, world):
    world.requests.append(request_object(NAME, phase="Pending"))
    code, _ = post(client, CANCEL, f"name={NAME}", groups="other")
    assert code == 403 and not world.patched


# -- leaks --------------------------------------------------------------------------------------------------------------


def test_groups_header_value_never_leaks(client, world, capsys):
    secret_groups = f"{SECRET_MARKER},/{GROUP}"
    _, page = post(client, APPLY, apply_body(confirm="wrong"), groups=secret_groups)
    _, page2 = get(client, groups=secret_groups)
    _, refused = post(client, APPLY, apply_body(), groups=SECRET_MARKER)
    out = capsys.readouterr()
    blob = "\n".join([page, page2, refused, out.out, out.err, repr(world.audit), repr(world.created)])
    assert SECRET_MARKER not in blob


def test_observed_document_is_shown_but_nothing_secret_is_read(world):
    """The portal reads only the document key; other ConfigMap keys never reach the view."""
    world.configmaps["rel-cluster-trust-observed"]["data"]["machineconfig"] = "etcd-secret-marker"
    observed = ct.read_observed()
    assert "etcd-secret-marker" not in repr(observed)
