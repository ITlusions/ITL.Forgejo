"""Pipeline parsers: uses refs, versions, status, workflow and action files."""

import pytest

from base.services.pipeline_parsers import (
    classify,
    latest_version,
    parse_action,
    parse_uses,
    parse_workflow,
    workflow_uses,
    worst_status,
)

SHA = "a" * 40

CALLER = f"""\
name: CI
on:
  push:
    branches: [main]
  pull_request:
jobs:
  build:
    uses: ITlusions/ci/.github/workflows/build.yml@v2
    with:
      x: 1
  test:
    needs: [build]
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@{SHA}  # v5.1.0
      - name: run
        run: echo hi
      - uses: ./.github/actions/local
      - uses: docker://ghcr.io/x/y@sha256:abc
"""

REUSABLE = """\
name: Build
on:
  workflow_call:
    inputs:
      x:
        type: string
jobs:
  b:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@main
"""


@pytest.mark.parametrize("raw, kind, repo, path, ref", [
    ("actions/checkout@v4", "tag", "actions/checkout", "", "v4"),
    ("actions/cache/restore@v4.1.0", "tag", "actions/cache", "restore", "v4.1.0"),
    ("a/b@main", "branch", "a/b", "", "main"),
    (f"a/b@{SHA}", "sha", "a/b", "", SHA),
    ("./local", "local", "", "", ""),
    ("docker://img@sha256:abc", "digest", "img", "", "sha256:abc"),
    ("docker://alpine:3.20", "image", "alpine", "", "3.20"),
])
def test_parse_uses(raw, kind, repo, path, ref):
    use = parse_uses(raw)
    assert (use["kind"], use["repo"], use["path"], use["ref"]) == (kind, repo, path, ref)


def test_version_hint_from_comment():
    assert parse_uses(f"a/b@{SHA}  # v5.1.0")["hint"] == "v5.1.0"


def test_latest_ignores_prereleases_and_non_versions():
    assert latest_version(["v1.2.0", "v1.10.0", "v2.0.0-rc.1", "nightly"]) == "v1.10.0"
    assert latest_version(["nightly"]) == ""


@pytest.mark.parametrize("ref, status", [("v4", "Current"), ("v4.2.2", "Current"), ("v4.1", "Outdated"), ("v3", "Outdated")])
def test_tag_status_by_precision(ref, status):
    assert classify(parse_uses(f"a/b@{ref}"), {"latest": "v4.2.2"})["status"] == status


def test_branch_is_floating_and_unknown_without_tags():
    assert classify(parse_uses("a/b@main"), {"latest": "v1.0.0"})["status"] == "Floating"
    assert classify(parse_uses("a/b@v1"), {})["status"] == "Unknown"


def test_sha_resolves_through_tag_listing_or_comment():
    info = {"latest": "v5.1.0", "sha_to_tag": {SHA: "v5.1.0"}}
    out = classify(parse_uses(f"a/b@{SHA}"), info)
    assert (out["status"], out["resolved"]) == ("Pinned", "v5.1.0")
    old = classify(parse_uses(f"a/b@{SHA}"), {"latest": "v6.0.0", "sha_to_tag": {SHA: "v5.1.0"}})
    assert old["status"] == "Outdated"
    assert classify(parse_uses(f"a/b@{SHA}"), {"latest": "v5.1.0"})["status"] == "Unresolved"
    assert classify(parse_uses(f"a/b@{SHA} # v5.1.0"), {"latest": "v5.1.0"})["status"] == "Pinned"


def test_worst_status_order():
    assert worst_status(["Current", "Outdated", "Floating"]) == "Floating"
    assert worst_status([]) == "Current"


def test_caller_workflow():
    wf = parse_workflow(CALLER, ".github/workflows/ci.yml")
    assert (wf["kind"], wf["name"], wf["file"]) == ("caller", "CI", "ci.yml")
    assert wf["on"] == ["push", "pull_request"]
    assert [j["id"] for j in wf["jobs"]] == ["build", "test"]
    assert wf["jobs"][0]["uses"].endswith("build.yml@v2")
    assert wf["jobs"][1]["needs"] == ["build"]
    refs = [(job, u["raw"]) for job, u in workflow_uses(wf)]
    assert refs[0] == ("build", "ITlusions/ci/.github/workflows/build.yml@v2")
    assert ("test", "actions/checkout@v4") in refs
    assert len(refs) == 5


def test_reusable_and_standalone_kinds():
    assert parse_workflow(REUSABLE, ".github/workflows/build.yml")["kind"] == "reusable"
    plain = "name: x\non: push\njobs:\n  a:\n    runs-on: x\n    steps:\n      - run: ls\n"
    wf = parse_workflow(plain, ".github/workflows/x.yml")
    assert (wf["kind"], wf["on"]) == ("standalone", ["push"])


def test_garbage_does_not_raise():
    assert parse_workflow("", "a.yml")["jobs"] == []
    assert parse_workflow(":::\n\t- [", "a.yml")["kind"] == "standalone"


def test_composite_action():
    text = "name: Setup\ndescription: Do it\nruns:\n  using: composite\n  steps:\n    - uses: actions/checkout@v4\n"
    act = parse_action(text, "actions/setup/action.yml")
    assert (act["name"], act["composite"], act["path"], act["uses"]) == ("Setup", True, "actions/setup", ["actions/checkout@v4"])
