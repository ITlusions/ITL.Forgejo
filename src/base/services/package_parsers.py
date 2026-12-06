"""Pure parsers for package source files: Dockerfile, Chart.yaml / Chart.lock / values.yaml,
pyproject.toml / setup.py and wheel filenames. No network access.
"""

import re


def _strip_quotes(value: str) -> str:
    return value.strip().strip("'\"")


def parse_source_file(kind: str, repo: str, path: str, text: str) -> dict:
    """One source package from a Chart.yaml / Dockerfile / pyproject.toml / setup.py, or None."""
    if kind == "helm":
        name = re.search(r"^name:\s*(\S+)", text, re.MULTILINE)
        version = re.search(r"^version:\s*(\S+)", text, re.MULTILINE)
        return {"type": "helm", "name": _strip_quotes(name.group(1)) if name else "", "version": _strip_quotes(version.group(1)) if version else "",
                "detail": ""} if name else None
    if kind == "pypi":
        name = version = ""
        try:
            import tomllib  # Python 3.11+
            data = tomllib.loads(text) if path.endswith(".toml") else {}
            proj = data.get("project") or (data.get("tool") or {}).get("poetry") or {}
            name, version = proj.get("name", ""), str(proj.get("version", "") or "")
        except Exception:  # noqa: BLE001, S110 - unparseable file just yields no package
            pass
        if not name and path.endswith("setup.py"):
            m = re.search(r"name\s*=\s*['\"]([^'\"]+)['\"]", text)
            v = re.search(r"version\s*=\s*['\"]([^'\"]+)['\"]", text)
            name, version = (m.group(1) if m else ""), (v.group(1) if v else "")
        return {"type": "pypi", "name": name, "version": version, "detail": ""} if name else None
    if kind == "container":
        froms = re.findall(r"^FROM\s+(\S+)", text, re.MULTILINE | re.IGNORECASE)
        directory = path.rsplit("/", 1)[0] if "/" in path else ""
        name = (directory.rsplit("/", 1)[-1] if directory else repo.split("/", 1)[-1]).lower()
        return {"type": "container", "name": name, "version": "", "detail": f"base {froms[-1]}" if froms else ""}
    return None


def _source_kind(path: str) -> str:
    base = path.rsplit("/", 1)[-1]
    if base == "Chart.yaml":
        return "helm"
    if base in ("pyproject.toml", "setup.py"):
        return "pypi"
    if base == "Dockerfile" or base.startswith("Dockerfile.") or base.endswith(".Dockerfile"):
        return "container"
    return ""


DOCKER_LAYER_INSTRUCTIONS = {"RUN", "COPY", "ADD"}



def parse_dockerfile(text: str) -> dict:
    """Stages with their instructions. RUN/COPY/ADD each create a filesystem layer; everything
    else is metadata. `copies_from` records COPY --from=<stage|image> edges between stages."""
    logical, buf = [], ""
    for raw in text.splitlines():
        s = raw.strip()
        if s.startswith("#"):
            continue
        if not s and not buf:
            continue
        if s.endswith("\\"):
            buf += s[:-1] + " "
            continue
        logical.append((buf + s).strip())
        buf = ""
    if buf.strip():
        logical.append(buf.strip())
    stages, global_args = [], []
    for line in logical:
        inst, _, args = line.partition(" ")
        inst, args = inst.upper(), args.strip()
        if inst == "FROM":
            m = re.match(r"(?:--platform=\S+\s+)?(\S+)(?:\s+AS\s+(\S+))?", args, re.IGNORECASE)
            stages.append({"index": len(stages), "base": m.group(1) if m else args, "name": (m.group(2) or "") if m else "",
                           "steps": [], "copies_from": []})
        elif stages:
            stages[-1]["steps"].append({"inst": inst, "args": args, "layer": inst in DOCKER_LAYER_INSTRUCTIONS})
            if inst == "COPY":
                m = re.search(r"--from=(\S+)", args)
                if m:
                    stages[-1]["copies_from"].append(m.group(1))
        elif inst == "ARG":
            global_args.append(args)
    final = stages[-1] if stages else None
    meta = {}
    if final:
        for step in final["steps"]:
            if step["inst"] in ("EXPOSE", "USER", "WORKDIR", "ENTRYPOINT", "CMD", "HEALTHCHECK", "VOLUME"):
                meta[step["inst"].lower()] = step["args"]
    warnings = []
    if final and "user" not in meta:
        warnings.append("No USER instruction in the final stage: the container runs as root.")
    for st in stages:
        base = st["base"]
        if base != "scratch" and not any(base == s["name"] for s in stages) and (":" not in base.split("/")[-1] or base.endswith(":latest")):
            warnings.append(f"Stage {st['index'] + 1} base `{base}` has no pinned tag.")
        for step in st["steps"]:
            if step["inst"] == "ADD" and re.search(r"https?://", step["args"]):
                warnings.append("ADD from a URL: prefer RUN curl with a checksum.")
    layers = sum(1 for st in stages for step in st["steps"] if step["layer"])
    final_layers = sum(1 for step in (final["steps"] if final else []) if step["layer"])
    return {"stages": stages, "global_args": global_args, "meta": meta, "warnings": warnings,
            "layers_total": layers, "layers_final": final_layers}


def parse_simple_yaml_list(text: str) -> tuple:
    """(top-level scalars, {section: [list items]}) for the Chart.yaml / Chart.lock shape: scalar
    keys, plus sections that are lists of scalars or lists of one-level mappings
    (dependencies, maintainers, ...). Not a general YAML parser."""
    scalars, sections, key, cur = {}, {}, None, None
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line[0] not in " \t-":
            name, _, val = line.partition(":")
            name, val = name.strip(), re.split(r"\s+#", val.strip())[0].strip()
            if val == "":
                key, cur = name, None
                sections[key] = []
            else:
                key, cur = None, None
                scalars[name] = _strip_quotes(val)
            continue
        if key is None:
            continue
        s = line.strip()
        if s.startswith("- "):
            s = s[2:].strip()
            if re.match(r"^[A-Za-z0-9_.-]+:\s", s + " ") and ":" in s:
                cur = {}
                sections[key].append(cur)
                k, _, v = s.partition(":")
                cur[k.strip()] = _strip_quotes(re.split(r"\s+#", v.strip())[0])
            else:
                cur = None
                sections[key].append(_strip_quotes(s))
        elif cur is not None and ":" in s:
            k, _, v = s.partition(":")
            cur[k.strip()] = _strip_quotes(re.split(r"\s+#", v.strip())[0])
    return scalars, sections


def parse_helm_chart(chart_text: str, lock_text: str, values_text: str) -> dict:
    meta, sections = parse_simple_yaml_list(chart_text)
    deps = [d for d in sections.get("dependencies", []) if isinstance(d, dict)]
    _lock_meta, lock_sections = parse_simple_yaml_list(lock_text) if lock_text else ({}, {})
    resolved = {d.get("name"): d.get("version", "") for d in lock_sections.get("dependencies", []) if isinstance(d, dict)}
    for d in deps:
        d["resolved"] = resolved.get(d.get("alias") or d.get("name")) or resolved.get(d.get("name"), "")
    top_keys = []
    for line in values_text.splitlines():
        m = re.match(r"^([A-Za-z0-9_.-]+):\s*(.*)$", line)
        if m and not line.startswith("#"):
            val = re.split(r"\s+#", m.group(2))[0].strip()
            top_keys.append((m.group(1), val if val and not val.startswith(("|", ">")) else ""))
    return {"meta": meta, "maintainers": [m for m in sections.get("maintainers", []) if isinstance(m, dict)],
            "keywords": [k for k in sections.get("keywords", []) if isinstance(k, str)],
            "deps": deps, "has_lock": bool(lock_text), "values": values_text, "values_keys": top_keys}


def parse_pep508(spec: str) -> dict:
    marker = ""
    if ";" in spec:
        spec, marker = spec.split(";", 1)
    m = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(\[[^\]]*\])?\s*(.*)$", spec)
    return {"name": m.group(1), "extras": (m.group(2) or "").strip("[]"), "spec": m.group(3).strip().strip("()"),
            "marker": marker.strip()} if m else {"name": spec.strip(), "extras": "", "spec": "", "marker": marker.strip()}


def parse_python_project(text: str, path: str) -> dict:
    out = {"name": "", "version": "", "description": "", "requires_python": "", "license": "", "authors": [], "deps": [],
           "optional": {}, "scripts": {}, "backend": "", "build_requires": [], "urls": {}, "classifiers": 0, "format": "pyproject.toml"}
    if path.endswith("setup.py"):
        out["format"] = "setup.py"
        for field, rx in (("name", r"name\s*=\s*['\"]([^'\"]+)"), ("version", r"version\s*=\s*['\"]([^'\"]+)"),
                          ("description", r"description\s*=\s*['\"]([^'\"]+)"), ("requires_python", r"python_requires\s*=\s*['\"]([^'\"]+)")):
            m = re.search(rx, text)
            out[field] = m.group(1) if m else ""
        m = re.search(r"install_requires\s*=\s*\[(.*?)\]", text, re.DOTALL)
        if m:
            out["deps"] = [parse_pep508(x) for x in re.findall(r"['\"]([^'\"]+)['\"]", m.group(1))]
        return out
    import tomllib
    data = tomllib.loads(text)
    proj = data.get("project") or {}
    poetry = (data.get("tool") or {}).get("poetry") or {}
    src = proj or poetry
    out.update(name=src.get("name", ""), version=str(src.get("version", "") or ""), description=src.get("description", "") or "",
               requires_python=proj.get("requires-python", "") or (poetry.get("dependencies") or {}).get("python", "") or "")
    lic = proj.get("license")
    out["license"] = lic if isinstance(lic, str) else (lic or {}).get("text", "") if isinstance(lic, dict) else ""
    out["authors"] = [a.get("name", "") if isinstance(a, dict) else str(a) for a in (proj.get("authors") or poetry.get("authors") or [])]
    out["deps"] = [parse_pep508(d) for d in proj.get("dependencies", [])] or [
        {"name": k, "extras": "", "spec": v if isinstance(v, str) else str(v.get("version", "")), "marker": ""}
        for k, v in (poetry.get("dependencies") or {}).items() if k.lower() != "python"]
    out["optional"] = {g: [parse_pep508(d) for d in ds] for g, ds in (proj.get("optional-dependencies") or {}).items()}
    out["scripts"] = dict(proj.get("scripts") or poetry.get("scripts") or {})
    build = data.get("build-system") or {}
    out["backend"] = build.get("build-backend", "")
    out["build_requires"] = list(build.get("requires", []))
    out["urls"] = dict(proj.get("urls") or {})
    out["classifiers"] = len(proj.get("classifiers") or [])
    return out


def parse_wheel_filename(filename: str) -> dict:
    """PEP 427: {dist}-{version}[-{build}]-{python}-{abi}-{platform}.whl, or an sdist."""
    if filename.endswith(".whl"):
        parts = filename[:-4].split("-")
        if len(parts) >= 5:
            py, abi, plat = parts[-3], parts[-2], parts[-1]
            return {"kind": "wheel", "python": py, "abi": abi, "platform": plat,
                    "pure": abi == "none" and plat == "any"}
    return {"kind": "sdist" if filename.endswith((".tar.gz", ".zip")) else "file"}
