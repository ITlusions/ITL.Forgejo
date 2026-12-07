"""Pure parsers for the Pipelines pages: workflow and composite action files, ``uses:`` references
and the ref status (current, pinned, outdated, floating, unresolved). No network access.

The portal has no YAML dependency, so the workflow files are read with a small indentation based
reader that extracts only what the pages need: the workflow name, its triggers and, per job, the
job level ``uses:`` (a call to a reusable workflow), ``needs:`` and the ``uses:`` of the steps.
GitHub workflow files are regular enough for this; anything the reader cannot place is ignored
instead of raising.
"""

import re

STATUS_ORDER = ["Unresolved", "Floating", "Outdated", "Unknown", "Pinned", "Current"]
_SHA = re.compile(r"^[0-9a-f]{40}$")
_VERSION = re.compile(r"^v?(\d+)(?:\.(\d+))?(?:\.(\d+))?(.*)$")
_USES = re.compile(r"^(\s*)(-\s+)?uses:\s*(.*?)\s*$")
_COMMENT_VERSION = re.compile(r"#\s*(v?\d+(?:\.\d+){0,2}\S*)")


def _strip_quotes(value: str) -> str:
    return value.strip().strip("'\"")


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _split_comment(value: str) -> tuple:
    """('value', 'comment') for ``value  # comment``; a ``#`` inside quotes is not a comment."""
    if value[:1] and value[:1] in "'\"":
        end = value.find(value[0], 1)
        if end > 0:
            return value[1:end], value[end + 1:].strip().lstrip("#").strip()
    match = re.search(r"\s+#", value)
    if match:
        return value[:match.start()].strip(), value[match.end():].strip()
    return value.strip(), ""


# ---- uses: references ----

def parse_uses(raw: str) -> dict:
    """One ``uses:`` value as a dict: kind (local, tag, sha, digest, branch, image), repo, path, ref.

    ``owner/repo/path@ref`` is a GitHub action or reusable workflow, ``docker://image@sha256:...`` a
    container image, ``./path`` something in the same repo."""
    value, comment = _split_comment(raw)
    value = _strip_quotes(value)
    hint = ""
    found = _COMMENT_VERSION.search("# " + comment) if comment else None
    if found:
        hint = found.group(1)
    base = {"raw": value, "repo": "", "path": "", "ref": "", "kind": "local", "hint": hint}
    if value.startswith("./") or value == ".":
        return base
    if value.startswith("docker://"):
        image = value[len("docker://"):]
        if "@" in image:
            name, ref = image.split("@", 1)
            return {**base, "repo": name, "ref": ref, "kind": "digest" if ref.startswith("sha256:") else "image"}
        name, sep, tag = image.rpartition(":")
        if sep and "/" not in tag:
            return {**base, "repo": name, "ref": tag, "kind": "image"}
        return {**base, "repo": image, "ref": "", "kind": "image"}
    left, _, ref = value.partition("@")
    parts = left.split("/")
    repo = "/".join(parts[:2])
    kind = "sha" if _SHA.match(ref) else "tag" if _VERSION.match(ref) else "branch"
    return {**base, "repo": repo, "path": "/".join(parts[2:]), "ref": ref, "kind": kind}


def short_ref(use: dict) -> str:
    if use["kind"] == "sha":
        return use["ref"][:7]
    if use["kind"] == "digest":
        return use["ref"][:14]
    return use["ref"]


# ---- versions ----

def version_key(tag: str):
    """(major, minor, patch, is_stable) of a tag that looks like a version, else None."""
    match = _VERSION.match(tag or "")
    if not match:
        return None
    major, minor, patch, rest = match.groups()
    return int(major), int(minor or 0), int(patch or 0), not rest.startswith("-")


def latest_version(tags: list) -> str:
    """The highest stable version among tag names, or '' when none looks like a version."""
    keyed = [(version_key(t), t) for t in tags]
    stable = [(k, t) for k, t in keyed if k and k[3]]
    return max(stable, key=lambda kt: kt[0][:3])[1] if stable else ""


def _behind(tag: str, latest: str) -> bool:
    """A tag is behind when it differs from the latest at the precision it was written: ``v4``
    is current while the latest is ``v4.2.2``, ``v4.1`` is not."""
    a, b = _VERSION.match(tag), _VERSION.match(latest)
    if not a or not b:
        return False
    for i in range(3):
        if a.group(i + 1) is None:
            return False
        if int(a.group(i + 1)) != int(b.group(i + 1) or 0):
            return True
    return False


def classify(use: dict, info: dict | None) -> dict:
    """Status of one ref. ``info`` is what is known about its source: ``latest`` (highest stable tag)
    and ``sha_to_tag`` (commit SHA to the most specific tag on it). Returns status, resolved, latest."""
    info = info or {}
    latest = info.get("latest", "")
    kind = use["kind"]
    out = {"status": "Current", "resolved": "", "latest": latest}
    if kind == "local":
        return {**out, "status": "Current", "latest": ""}
    if kind == "branch":
        return {**out, "status": "Floating"}
    if kind in ("sha", "digest"):
        resolved = info.get("sha_to_tag", {}).get(use["ref"], "") or use["hint"]
        if not resolved:
            return {**out, "status": "Unresolved"}
        out["resolved"] = resolved
        if not latest or not version_key(resolved):
            return {**out, "status": "Unknown"}
        return {**out, "status": "Outdated" if _behind(resolved, latest) else "Pinned"}
    if not latest or not version_key(use["ref"]):
        return {**out, "status": "Unknown"}
    return {**out, "status": "Outdated" if _behind(use["ref"], latest) else "Current"}


def worst_status(statuses) -> str:
    present = set(statuses)
    return next((s for s in STATUS_ORDER if s in present), "Current")


# ---- workflow files ----

def _triggers(lines: list, start: int) -> list:
    """Trigger names of the ``on:`` block that starts at lines[start]."""
    head = lines[start].split(":", 1)[1]
    inline, _ = _split_comment(head)
    if inline.strip():
        text = inline.strip().strip("[]")
        return [_strip_quotes(t) for t in text.split(",") if t.strip()]
    found, child = [], None
    for line in lines[start + 1:]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if _indent(line) == 0:
            break
        child = _indent(line) if child is None else child
        if _indent(line) == child:
            text = line.strip()
            text = text[2:].strip() if text.startswith("- ") else text.split(":", 1)[0]
            found.append(_strip_quotes(text))
    return found


def _job_blocks(lines: list, start: int):
    """(job_id, [lines]) for every job under the ``jobs:`` key at lines[start]."""
    child, current, block = None, None, []
    for line in lines[start + 1:]:
        if not line.strip() or line.lstrip().startswith("#"):
            if current:
                block.append(line)
            continue
        if _indent(line) == 0:
            break
        child = _indent(line) if child is None else child
        match = re.match(r"^\s*([\w.-]+|\"[^\"]+\"|'[^']+'):\s*(#.*)?$", line)
        if _indent(line) == child and match:
            if current:
                yield current, block
            current, block = _strip_quotes(match.group(1)), []
        elif current:
            block.append(line)
    if current:
        yield current, block


def _parse_job(job_id: str, block: list) -> dict:
    job = {"id": job_id, "uses": "", "hint": "", "needs": [], "runs_on": "", "steps": []}
    key_indent = min((_indent(ln) for ln in block if ln.strip() and not ln.lstrip().startswith("#")), default=0)
    for line in block:
        found = _USES.match(line)
        if found and found.group(3):
            if _indent(line) == key_indent and not found.group(2):
                job["uses"] = found.group(3)
            else:
                job["steps"].append(found.group(3))
            continue
        top = re.match(r"^\s*(needs|runs-on):\s*(.*?)\s*$", line)
        if top and _indent(line) == key_indent:
            value, _ = _split_comment(top.group(2))
            if top.group(1) == "needs":
                job["needs"] = [_strip_quotes(v) for v in value.strip("[]").split(",") if v.strip()]
            else:
                job["runs_on"] = _strip_quotes(value.strip("[]"))
    return job


def parse_workflow(text: str, path: str) -> dict:
    """One workflow file: file name, display name, triggers, jobs and its kind.

    kind is ``reusable`` (it has a ``workflow_call`` trigger, other repos call it), ``caller``
    (a job calls a reusable workflow) or ``standalone`` (jobs run their own steps)."""
    lines = text.splitlines()
    name, triggers, jobs = "", [], []
    for i, line in enumerate(lines):
        if _indent(line) != 0 or not line.strip() or line.startswith("#"):
            continue
        key = line.split(":", 1)[0].strip().strip("'\"")
        if key == "name":
            name = _strip_quotes(_split_comment(line.split(":", 1)[1])[0])
        elif key in ("on", "true"):
            triggers = _triggers(lines, i)
        elif key == "jobs":
            jobs = [_parse_job(jid, block) for jid, block in _job_blocks(lines, i)]
    file = path.rsplit("/", 1)[-1]
    kind = "reusable" if "workflow_call" in triggers else "caller" if any(j["uses"] for j in jobs) else "standalone"
    return {"file": file, "path": path, "name": name or file, "on": triggers, "jobs": jobs, "kind": kind}


def parse_action(text: str, path: str) -> dict:
    """A composite action file (action.yml): name, description, whether it is composite and its steps' uses."""
    name = description = ""
    composite = False
    steps = []
    for line in text.splitlines():
        if _indent(line) == 0 and line.startswith("name:"):
            name = _strip_quotes(_split_comment(line.split(":", 1)[1])[0])
        elif _indent(line) == 0 and line.startswith("description:"):
            description = _strip_quotes(_split_comment(line.split(":", 1)[1])[0])
        elif re.match(r"^\s+using:\s*['\"]?composite", line):
            composite = True
        else:
            found = _USES.match(line)
            if found and found.group(3):
                steps.append(found.group(3))
    directory = path.rsplit("/", 1)[0] if "/" in path else ""
    return {"path": directory, "file": path, "name": name or directory.rsplit("/", 1)[-1] or "action",
            "description": description, "composite": composite, "uses": steps}


def workflow_uses(workflow: dict) -> list:
    """Every ``uses:`` of a workflow as (job id, parsed use), in file order."""
    out = []
    for job in workflow["jobs"]:
        if job["uses"]:
            out.append((job["id"], parse_uses(job["uses"])))
        out.extend((job["id"], parse_uses(s)) for s in job["steps"])
    return out
