# crd-path

The `CIIntegration` custom-resource onboarding mechanism - the newer alternative to the
`values-list/` Helm-hook path, reconciled on a schedule instead of during `helm upgrade`. See
[docs/1-ci-integrations/1.4-onboarding-crd.md](../../../../../docs/1-ci-integrations/1.4-onboarding-crd.md)
and [1.5-reconciler-internals.md](../../../../../docs/1-ci-integrations/1.5-reconciler-internals.md)
for the full walkthrough and reconciler internals.

## Files

Each is its own folder (one template each).

| File | Does |
|---|---|
| `instances/instances.yaml` | Renders each `ciIntegrationInstances` values.yaml entry into a real `CIIntegration` CR, applied like any other templated resource. The reconciler (below) then reconciles it independently of any later `helm upgrade`. |
| `admin-access-rbac/admin-access-rbac.yaml` | Who can create/edit/delete `CIIntegration` resources, beyond cluster-admins. Two ClusterRoles (`ci-integration-operator`, `ci-integration-viewer`) plus optional RoleBindings from `ciIntegrationAdmins`/`ciIntegrationViewers` in values.yaml. |
| `reconciler-access-rbac/reconciler-access-rbac.yaml` | RBAC for the reconciler CronJob below - one ServiceAccount, used in two namespaces (Forgejo's own, for exec + CR read/write; the Keycloak namespace, for the client secret/`KeycloakOIDCClient`/audience ConfigMap it manages there). |
| `reconciler-cronjob/reconciler-cronjob.yaml` | The scheduled reconciler itself - a CronJob running `scripts/ci-integrations/crd-path/reconcile_ci_integrations.py` on `ciIntegrationController.schedule` (default every 5 minutes). |

## `admin-access-rbac.yaml`: why it's a separate, unaggregated ClusterRole

`ci-integration-operator` is deliberately plain - no
`rbac.authorization.k8s.io/aggregate-to-{view,edit,admin}` label - so it's never implicitly
picked up by the cluster's built-in edit/admin ClusterRoles. Granting this access always needs
an explicit RoleBinding, so broadening namespace-edit access for something unrelated can never
silently also grant the right to mint a new Keycloak client + Forgejo bot account with
package-write. A `CIIntegration` is a meaningfully privileged object to create - see
[1.2-security.md](../../../../../docs/1-ci-integrations/1.2-security.md) and
[1.7-access-control.md](../../../../../docs/1-ci-integrations/1.7-access-control.md).

## `reconciler-cronjob.yaml`: the initContainer trick

One initContainer puts a real binary on `PATH` for the `python:3.12-slim` main container without
building a custom image:

- `kubectl-bin` copies `kubectl` out of the `alpine/kubectl` image.

The `gh` CLI is not an initContainer any more: it is only needed per-CR when
`spec.configureGithub: true` (off by default), so `ensure_gh()` in the script downloads the pinned,
checksum-verified release into `/shared` the first time a pass needs it. Runs without
`configureGithub` never download it.

`EXEC_STRATEGY`/`EXEC_SHIM_URL` env vars switch between direct `kubectl exec` and the exec-shim
HTTP endpoint depending on `execHardening.strategy` - see
[docs/5-exec-hardening/5.1-overview.md](../../../../../docs/5-exec-hardening/5.1-overview.md)
and [templates/security/README.md](../../security/README.md).

## `reconcile_ci_integrations.py` (in `scripts/ci-integrations/crd-path/`)

Reconciles every `CIIntegration` CR in `CR_NAMESPACE` on each scheduled run (not a live watch -
see 1.4 for why). Each CR gets the same five idempotent steps the `values-list/` path drives via
Helm hooks, but this script is deliberately self-contained (duplicates rather than imports the
small Keycloak Admin REST helpers from `set_audience_mapper.py`) so one file can be read top to
bottom to see everything one reconcile pass does. One CR's failure is caught and recorded in its
own `.status`, never allowed to stop the rest.

Only one step still needs `kubectl exec`: `create-authorized-integration` has no REST
equivalent. Everything else, including bot-account creation, goes through Forgejo's own Admin
REST API instead - not a narrower permission, but it lands on Forgejo's audit log instead of an
untraced shell command.

**Auth strategies**: implemented as one class per strategy behind a `CIAuthStrategy` ABC
(`ClientSecretStrategy`, `SignedJwtStrategy`, `GithubOidcStrategy`, `ForgejoOidcStrategy`,
`MtlsStrategy`), registered in a `STRATEGIES` dict `reconcile()` dispatches through.
`github-oidc`/`forgejo-oidc`/`signed-jwt` auto-generation are CRD-path-only - the `values-list/`
Helm-hook templates `fail` with a clear message if those strategies are set there. See
[1.9-signed-jwt-auth.md](../../../../../docs/1-ci-integrations/1.9-signed-jwt-auth.md) for the
full comparison of all five strategies, live-test results, and known gaps (`mtls` blocked by an
ingress prerequisite, `forgejo-oidc` blocked by a token-issuance gap on this instance).

**Repo scope (github-oidc/forgejo-oidc only)**: `spec.repoName` (single repo), `spec.repoNames`
(explicit list), or neither (org-wide - every repo under `spec.repoOrg`) - mutually exclusive,
picked by `_OidcStrategy._issuer_and_claims()`. Single-repo uses `--claim-eq`; a list uses
`--claim-in`/`--claim-glob-in` (one Authorized Integration matching any repo in the list, same
bot/scope for all of them); org-wide uses `--claim-eq repository_owner=...` (github-oidc) or a
`*`-glob on `sub` (forgejo-oidc). `client-secret`/`signed-jwt` still require a single
`repoName` - one Keycloak client owns one repo, there's no claim to widen. Broader scope is a
real blast-radius tradeoff, not just convenience - see `crds/ciintegration.yaml`'s own
`repoNames` description and docs/1-ci-integrations/1.2-security.md's note on `packages.write`
getting its own client instead of sharing `packages.read`'s, for the same reasoning one level up.
