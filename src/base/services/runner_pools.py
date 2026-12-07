"""New runner pool wizard: validation and the generated, reviewed artefacts.

Pools are managed by the Helm chart (values ``actionsRunner``), so nothing here applies anything. The
wizard validates the inputs and renders (a) a values snippet that reconfigures the chart-managed pool and
(b) a manifest for an *additional* pool that an operator applies by hand, plus the exact commands. Every
value that reaches the output is validated first and emitted as a JSON string (valid YAML), so an input
cannot add keys or lines to the manifest.
"""

import json
import re

DEFAULT_IMAGE = "code.forgejo.org/forgejo/runner:13.2.2"
DEFAULT_DIND_IMAGE = "docker:27-dind"
DEFAULT_RELEASE = "forgejo"
DEFAULT_NAMESPACE = "forgejo-runners"
MAX_REPLICAS = 10
MAX_CAPACITY = 16
STEPS = ["Basics", "Labels and scaling", "Identity", "Review"]

NAME_RE = re.compile(r"^[a-z0-9]([-a-z0-9]{0,38}[a-z0-9])?$")
IMAGE_RE = re.compile(r"^[a-z0-9][a-z0-9._/-]{0,200}:[A-Za-z0-9._-]{1,128}$")
LABEL_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$")
LABEL_IMAGE_RE = re.compile(r"^[a-z0-9][a-z0-9._/:@-]{0,250}$")


def defaults(current: dict | None = None) -> dict:
    """Form values for a fresh wizard, seeded from the live pool when there is one."""
    cur = current or {}
    return {"platform": "forgejo", "scope": "instance", "name": "", "image": cur.get("image") or DEFAULT_IMAGE,
            "labels": "\n".join(cur.get("label_specs") or ["ubuntu-latest:docker://node:20-bookworm"]),
            "replicas": str(cur.get("desired") or 1), "capacity": str(cur.get("capacity") or 2)}


def parse_labels(text: str) -> tuple:
    """(labels, errors): ``name`` or ``name:host`` or ``name:docker://image``, one per line or comma."""
    labels, errors = [], []
    for raw in re.split(r"[\n,]+", text or ""):
        item = raw.strip()
        if not item:
            continue
        name, _, target = item.partition(":")
        if not LABEL_NAME_RE.match(name):
            errors.append(f"label {item!r}: the name may use letters, digits, dot, dash and underscore")
        elif target and target != "host" and not (target.startswith("docker://") and LABEL_IMAGE_RE.match(target[9:])):
            errors.append(f"label {item!r}: after the colon use 'host' or 'docker://<image>'")
        elif item not in labels:
            labels.append(item)
    if not labels and not errors:
        errors.append("add at least one label; a job's runs-on picks a runner by label")
    return labels, errors


def _int(text, lo, hi, what) -> tuple:
    try:
        n = int(str(text).strip())
    except ValueError:
        return None, f"{what} must be a whole number"
    if not lo <= n <= hi:
        return None, f"{what} must be between {lo} and {hi}"
    return n, ""


def validate(step: int, form: dict) -> dict:
    """Errors for one step: {field: message}. Empty means the step is valid."""
    errors: dict = {}
    if step == 1:
        if form.get("platform") != "forgejo":
            errors["platform"] = "only Forgejo runners exist in this stack; there is no GitHub ARC here"
        if form.get("scope") != "instance":
            errors["scope"] = "the chart registers runners with the instance token, so only instance scope is supported"
        if not NAME_RE.match(form.get("name", "")):
            errors["name"] = "lowercase letters, digits and dashes, 1 to 40 characters, starting and ending with a letter or digit"
        if not IMAGE_RE.match(form.get("image", "")):
            errors["image"] = "use <repository>:<tag>, for example code.forgejo.org/forgejo/runner:13.2.2"
    if step == 2:
        _labels, label_errors = parse_labels(form.get("labels", ""))
        if label_errors:
            errors["labels"] = "; ".join(label_errors)
        _n, msg = _int(form.get("replicas", ""), 0, MAX_REPLICAS, "replicas")
        if msg:
            errors["replicas"] = msg
        _n, msg = _int(form.get("capacity", ""), 1, MAX_CAPACITY, "capacity per pod")
        if msg:
            errors["capacity"] = msg
    return errors


def first_invalid_step(form: dict) -> int | None:
    for step in (1, 2):
        if validate(step, form):
            return step
    return None


def _split_image(image: str) -> tuple:
    repo, _, tag = image.rpartition(":")
    return repo, tag


def values_snippet(form: dict) -> str:
    """Helm values that reconfigure the chart-managed pool (``actionsRunner``)."""
    labels, _ = parse_labels(form["labels"])
    repo, tag = _split_image(form["image"])
    lines = ["actionsRunner:", "  enabled: true", f"  replicas: {int(form['replicas'])}",
             f"  capacityPerPod: {int(form['capacity'])}", "  image:", f"    repository: {json.dumps(repo)}",
             f"    tag: {json.dumps(tag)}", "  labels:"]
    lines += [f"    - {json.dumps(label)}" for label in labels]
    return "\n".join(lines) + "\n"


def manifest(form: dict, release: str = DEFAULT_RELEASE, namespace: str = DEFAULT_NAMESPACE,
             dind_image: str = DEFAULT_DIND_IMAGE, release_namespace: str = DEFAULT_RELEASE) -> str:
    """ConfigMap + Deployment for one more pool, reusing the chart's register script ConfigMap and
    registration-token Secret. Its labels do not overlap the chart pool's selector."""
    labels, _ = parse_labels(form["labels"])
    name = form["name"]
    q = json.dumps
    label_lines = "\n".join(f"        - {q(label)}" for label in labels)
    return f"""apiVersion: v1
kind: ConfigMap
metadata:
  name: {name}-config
  namespace: {namespace}
data:
  config.yaml: |
    log:
      level: info
    runner:
      file: .runner
      capacity: {int(form['capacity'])}
      labels:
{label_lines}
    cache:
      enabled: true
    container:
      network: ""
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: {name}
  namespace: {namespace}
  labels:
    app.kubernetes.io/name: {name}
    app.kubernetes.io/part-of: forgejo-actions-runner
spec:
  replicas: {int(form['replicas'])}
  selector:
    matchLabels:
      app.kubernetes.io/name: {name}
  template:
    metadata:
      labels:
        app.kubernetes.io/name: {name}
        app.kubernetes.io/part-of: forgejo-actions-runner
    spec:
      containers:
        - name: dind
          image: {q(dind_image)}
          securityContext:
            privileged: true
          env:
            - name: DOCKER_TLS_CERTDIR
              value: ""
          volumeMounts:
            - name: docker-lib
              mountPath: /var/lib/docker
        - name: runner
          image: {q(form['image'])}
          env:
            - name: DOCKER_HOST
              value: "tcp://localhost:2375"
            - name: GITEA_INSTANCE_URL
              value: "http://{release}-http.{release_namespace}.svc.cluster.local:3000"
            - name: GITEA_RUNNER_NAME
              valueFrom:
                fieldRef:
                  fieldPath: metadata.name
          command: ["sh", "/scripts/register_and_run_runner.sh"]
          volumeMounts:
            - name: config
              mountPath: /config
              readOnly: true
            - name: creds
              mountPath: /var/run/secrets/creds
              readOnly: true
            - name: script
              mountPath: /scripts
              readOnly: true
      volumes:
        - name: config
          configMap:
            name: {name}-config
        - name: docker-lib
          emptyDir: {{}}
        - name: creds
          secret:
            secretName: {release}-actions-runner-token
        - name: script
          configMap:
            name: {release}-register-and-run-runner
            defaultMode: 0755
"""


def commands(form: dict, release: str = DEFAULT_RELEASE, namespace: str = DEFAULT_NAMESPACE,
             release_namespace: str = DEFAULT_RELEASE) -> dict:
    """The exact commands for each route, as shell text."""
    name = form["name"]
    return {
        "values": (f"# save the snippet as runner-values.yaml, then (chart reference and release namespace are yours):\n"
                   f"helm upgrade {release} <chart> --namespace {release_namespace} --reuse-values -f runner-values.yaml\n"
                   f"kubectl -n {namespace} rollout status deployment/{release}-actions-runner"),
        "manifest": (f"# save the manifest as pool-{name}.yaml, then:\n"
                     f"kubectl apply -f pool-{name}.yaml\n"
                     f"kubectl -n {namespace} rollout status deployment/{name}"),
    }
