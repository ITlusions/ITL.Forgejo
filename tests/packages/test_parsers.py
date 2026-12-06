"""Source file parsers: pure functions, compared with the legacy module where it makes sense."""

import legacy

from base.services import package_parsers as parsers

DOCKERFILE = """# syntax=docker/dockerfile:1
ARG PY=3.13
FROM python:3.13 AS build
WORKDIR /src
COPY . .
RUN pip install \\
    --no-cache-dir build
FROM python:3.13-slim
COPY --from=build /src/dist /app
ADD https://example.com/x.tar.gz /opt/
ENV A=1
EXPOSE 8080
CMD ["python", "-m", "app"]
"""

CHART = """apiVersion: v2
name: itl-forgejo
version: 0.10.0   # bumped
appVersion: "1.2.3"
description: Forgejo on Talos
keywords:
  - git
  - forge
maintainers:
  - name: Niels
    email: n@example.com
dependencies:
  - name: postgresql
    version: "15.x"
    repository: https://charts.example.com
    condition: postgresql.enabled
  - name: redis
    alias: cache
    version: 19.0.0
    repository: oci://registry.example.com/charts
"""

LOCK = """dependencies:
- name: postgresql
  repository: https://charts.example.com
  version: 15.5.2
- name: redis
  repository: oci://registry.example.com/charts
  version: 19.0.1
digest: sha256:abc
"""

VALUES = """# comment
replicaCount: 2
image:
  repository: forgejo
config: |
  multi
service:
  port: 3000 # inline
"""

PYPROJECT = """[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[project]
name = "itl-cli"
version = "2.0.1"
description = "CLI"
requires-python = ">=3.11"
license = {text = "MIT"}
authors = [{name = "Niels"}]
dependencies = ["requests>=2.31", "rich[jupyter]>=13; python_version >= '3.9'"]
classifiers = ["A", "B"]

[project.optional-dependencies]
dev = ["pytest"]

[project.scripts]
itl = "itl.cli:main"

[project.urls]
Home = "https://example.com"
"""

SETUP_PY = """from setuptools import setup
setup(name='legacy-lib', version='0.3', description='old', python_requires='>=3.8',
      install_requires=['six', 'attrs>=21'])
"""


def test_dockerfile_stages_layers_and_meta():
    info = parsers.parse_dockerfile(DOCKERFILE)
    assert [s["base"] for s in info["stages"]] == ["python:3.13", "python:3.13-slim"]
    assert info["stages"][0]["name"] == "build"
    assert info["global_args"] == ["PY=3.13"]
    assert info["stages"][1]["copies_from"] == ["build"]
    # RUN with a line continuation is one instruction
    run = next(s for s in info["stages"][0]["steps"] if s["inst"] == "RUN")
    assert run["args"] == "pip install  --no-cache-dir build"
    assert info["layers_total"] == 4 and info["layers_final"] == 2
    assert info["meta"] == {"expose": "8080", "cmd": '["python", "-m", "app"]'}


def test_dockerfile_warnings():
    info = parsers.parse_dockerfile(DOCKERFILE)
    assert "No USER instruction in the final stage: the container runs as root." in info["warnings"]
    assert "ADD from a URL: prefer RUN curl with a checksum." in info["warnings"]
    untagged = parsers.parse_dockerfile("FROM alpine\nUSER 1000\n")
    assert untagged["warnings"] == ["Stage 1 base `alpine` has no pinned tag."]
    clean = parsers.parse_dockerfile("FROM scratch\nUSER 1000\n")
    assert clean["warnings"] == []
    assert parsers.parse_dockerfile("")["stages"] == []


def test_dockerfile_matches_legacy():
    m = legacy.load()
    assert parsers.parse_dockerfile(DOCKERFILE) == m.parse_dockerfile(DOCKERFILE)


def test_helm_chart_lock_and_values():
    chart = parsers.parse_helm_chart(CHART, LOCK, VALUES)
    assert chart["meta"]["name"] == "itl-forgejo" and chart["meta"]["version"] == "0.10.0"
    assert chart["meta"]["appVersion"] == "1.2.3"
    assert chart["keywords"] == ["git", "forge"]
    assert chart["maintainers"][0]["name"] == "Niels"
    assert [d["name"] for d in chart["deps"]] == ["postgresql", "redis"]
    assert [d["resolved"] for d in chart["deps"]] == ["15.5.2", "19.0.1"]
    assert chart["has_lock"] is True
    assert [k for k, _ in chart["values_keys"]] == ["replicaCount", "image", "config", "service"]
    assert dict(chart["values_keys"])["replicaCount"] == "2"
    assert dict(chart["values_keys"])["config"] == ""  # block scalar is not shown as a default


def test_helm_chart_without_lock_or_values():
    chart = parsers.parse_helm_chart(CHART, "", "")
    assert chart["has_lock"] is False
    assert all(d["resolved"] == "" for d in chart["deps"])
    assert chart["values_keys"] == []


def test_helm_matches_legacy():
    m = legacy.load()
    assert parsers.parse_helm_chart(CHART, LOCK, VALUES) == m.parse_helm_chart(CHART, LOCK, VALUES)


def test_pyproject_parsing():
    proj = parsers.parse_python_project(PYPROJECT, "pyproject.toml")
    assert (proj["name"], proj["version"], proj["requires_python"], proj["license"]) == ("itl-cli", "2.0.1", ">=3.11", "MIT")
    assert proj["authors"] == ["Niels"] and proj["classifiers"] == 2
    assert proj["backend"] == "hatchling.build" and proj["build_requires"] == ["hatchling"]
    assert proj["scripts"] == {"itl": "itl.cli:main"}
    names = {d["name"]: d for d in proj["deps"]}
    assert names["requests"]["spec"] == ">=2.31"
    assert names["rich"]["extras"] == "jupyter" and names["rich"]["marker"] == "python_version >= '3.9'"
    assert [d["name"] for d in proj["optional"]["dev"]] == ["pytest"]


def test_poetry_project():
    text = '[tool.poetry]\nname = "p"\nversion = "1.0"\n[tool.poetry.dependencies]\npython = "^3.11"\nflask = "^3"\n'
    proj = parsers.parse_python_project(text, "pyproject.toml")
    assert proj["name"] == "p" and proj["requires_python"] == "^3.11"
    assert [(d["name"], d["spec"]) for d in proj["deps"]] == [("flask", "^3")]


def test_setup_py_parsing():
    proj = parsers.parse_python_project(SETUP_PY, "pkg/setup.py")
    assert (proj["name"], proj["version"], proj["format"], proj["requires_python"]) == ("legacy-lib", "0.3", "setup.py", ">=3.8")
    assert [d["name"] for d in proj["deps"]] == ["six", "attrs"]


def test_python_matches_legacy():
    m = legacy.load()
    assert parsers.parse_python_project(PYPROJECT, "pyproject.toml") == m.parse_python_project(PYPROJECT, "pyproject.toml")
    assert parsers.parse_python_project(SETUP_PY, "setup.py") == m.parse_python_project(SETUP_PY, "setup.py")


def test_wheel_filenames():
    pure = parsers.parse_wheel_filename("itl_cli-2.0.1-py3-none-any.whl")
    assert pure == {"kind": "wheel", "python": "py3", "abi": "none", "platform": "any", "pure": True}
    binary = parsers.parse_wheel_filename("numpy-2.0.0-1-cp313-cp313-manylinux_2_28_x86_64.whl")
    assert binary["pure"] is False and binary["platform"] == "manylinux_2_28_x86_64"
    assert parsers.parse_wheel_filename("itl-cli-2.0.1.tar.gz") == {"kind": "sdist"}
    assert parsers.parse_wheel_filename("itl-cli-2.0.1.zip") == {"kind": "sdist"}
    assert parsers.parse_wheel_filename("README") == {"kind": "file"}
    assert parsers.parse_wheel_filename("bad.whl") == {"kind": "file"}


def test_parse_source_file_per_kind():
    helm = parsers.parse_source_file("helm", "o/r", "charts/x/Chart.yaml", CHART)
    assert helm == {"type": "helm", "name": "itl-forgejo", "version": "0.10.0", "detail": ""}
    py = parsers.parse_source_file("pypi", "o/r", "pyproject.toml", PYPROJECT)
    assert (py["name"], py["version"]) == ("itl-cli", "2.0.1")
    docker = parsers.parse_source_file("container", "o/repo", "images/App/Dockerfile", DOCKERFILE)
    assert docker == {"type": "container", "name": "app", "version": "", "detail": "base python:3.13-slim"}
    root = parsers.parse_source_file("container", "o/Repo", "Dockerfile", "FROM alpine:3\n")
    assert root["name"] == "repo"
    assert parsers.parse_source_file("helm", "o/r", "Chart.yaml", "no name here") is None
    assert parsers.parse_source_file("other", "o/r", "x", "") is None


def test_source_kind():
    assert parsers._source_kind("a/Chart.yaml") == "helm"
    assert parsers._source_kind("a/setup.py") == "pypi"
    assert parsers._source_kind("Dockerfile.prod") == "container"
    assert parsers._source_kind("api.Dockerfile") == "container"
    assert parsers._source_kind("README.md") == ""


def test_diagrams_match_legacy():
    from base.services import package_diagrams as diagrams
    m = legacy.load()
    deps = [("redis", "oci:// registry.example.com", "19.0.0"), ("a" * 60, "local", ""), ("<x>", "d", "t" * 30)]
    assert diagrams.dependency_diagram_svg("chart", "v1", deps) == m.dependency_diagram_svg("chart", "v1", deps)
    assert diagrams.dependency_diagram_svg("empty", "v?", []) == m.dependency_diagram_svg("empty", "v?", [])
    stages = parsers.parse_dockerfile(DOCKERFILE)["stages"]
    assert diagrams.dockerfile_diagram_svg(stages) == m.dockerfile_diagram_svg(stages)
