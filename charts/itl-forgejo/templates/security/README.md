# security (exec-hardening)

Narrows what the `ci-integration-reconciler` and `org-rbac-reconciler` CronJobs' `pods/exec`
grant can actually be used for - both need to run `forgejo`/`gitea` CLI commands inside the
Forgejo pod, which otherwise means a broad "exec into this pod, run anything" RBAC grant.
Controlled by `execHardening.enabled`/`execHardening.strategy` in `values.yaml`.

See `docs/5-exec-hardening/5.1-overview.md` for the full finding and live results this folder
only summarizes.

## The three strategies

Not three equal alternatives - `shim` and `kyverno` are alternative ways to actually restrict
exec; `tetragon` is a detection layer you can add on top of either (or neither), not a
replacement for them.

| Strategy | File | What it does |
|---|---|---|
| `shim` (default) | `shim-proxy.yaml` | Both reconcilers **lose** `pods/exec` entirely. One dedicated Deployment holds it instead, exposing exactly two HTTP endpoints - its own code is the allowlist, no broad RBAC grant anywhere. No external dependency. |
| `kyverno` | `kyverno-policy.yaml` | Both reconcilers **keep** `pods/exec`, but a `ClusterPolicy` restricts what command they can run, at admission time. Needs Kyverno (already installed on this cluster). |
| `tetragon` | `tetragon-policy.yaml` | Not access control - flags every `forgejo`/`gitea` exec in the pod as a tripwire (`Post` only, never blocks). Can't see *which* ServiceAccount caused the exec, so can't enforce per-reconciler restriction on its own - layer it on top of one of the other two. |

`execHardening.enabled: false` reverts to the original, unrestricted shape (both reconcilers
keep a plain `pods/exec` grant, nothing in this folder renders).

## shim-proxy.yaml

The shim's own `Deployment` + `Service` + a dedicated `ServiceAccount`/`Role`/`RoleBinding`
(the only thing left holding `pods/exec`/`apps/deployments:get`) + a bearer-token `Secret`
callers present. Script: `scripts/security/exec_shim.py`.

```yaml
# a reconciler's own RBAC, e.g. templates/ci-integrations/crd-path/reconciler-access-rbac.yaml
rules:
  {{- if not (and .Values.execHardening.enabled (eq .Values.execHardening.strategy "shim")) }}
  - apiGroups: [""]
    resources: ["pods/exec"]
    verbs: ["create"]
  {{- end }}   # dropped under "shim" - calls the exec-shim's HTTP endpoints instead
```

Gotcha: the script is mounted from a ConfigMap, which Kubernetes does **not** restart pods for
on its own - confirmed live that without the `checksum/exec-shim-script` pod annotation,
`helm upgrade` silently left the old script running even though the new ConfigMap content was
already applied.

## kyverno-policy.yaml

A `ClusterPolicy` (`forgejo-restrict-exec`) intercepting `Pod/exec` `CONNECT` operations,
matching the requested command against each reconciler's own allowed prefix.

Live-verified against this cluster's Kyverno (v1.19.2), not assumed from docs:
- `kinds: ["Pod/exec"]` + `operations: [CONNECT]` is genuinely intercepted - a real `kubectl
  exec` got denied, and the webhook only registers a `pods/exec` rule once a policy asks for it.
- `exclude.any[].subjects` by Group bypasses the rule - tested with `system:masters`.
- Command matching works via `join(' ', request.object.command[0:N])` against a fixed prefix,
  not full-string equality (real commands carry variable args) - tested with `--as`/`--as-group`
  impersonation: matching prefix passes through, non-matching is denied before reaching the pod.
- Uses the `kyverno.io/v1 ClusterPolicy` kind this cluster's existing policies already use, not
  the newer CEL-based `policies.kyverno.io` kind this cluster hasn't adopted.

## tetragon-policy.yaml

A `TracingPolicy` (`<release>-tetragon-exec-tripwire`) that `Post`s (never `Sigkill`s) on every
exec of the `forgejo`/`gitea` binary in the Forgejo pod, regardless of caller.

Live-verified against this cluster's Tetragon (v1.7.1):
- Hooking `sys_execve` directly produced no event (kprobe spec issue, not pursued further).
- Hooking `security_bprm_check` with `linux_binprm` + `Postfix "/gitea"` fires reliably for
  every `forgejo` CLI invocation and not for unrelated commands (tested: a real `forgejo admin
  auth list` vs. a plain `echo` in the same pod) - this is the hook actually used.
- Forgejo re-execs into the real `gitea` binary with rewritten arguments on every CLI call (two
  separate exec events, two different binary paths) - this policy's match fired on the first of
  those two, enough to reliably flag the activity. Not independently re-verified against the
  second exec stage or the main server's own `web` startup path (restarting the live pod to
  test that wasn't worth the disruption) - treat this as "reliably flags CLI admin activity",
  not an exhaustively characterized binary-match.
