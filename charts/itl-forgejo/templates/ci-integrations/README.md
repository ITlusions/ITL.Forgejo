# templates/ci-integrations

Renders the onboarding mechanism for **ITlusions Trusted OIDC Publishers/Consumers** - see
[docs/1-ci-integrations/1.1-overview.md](../../../../docs/1-ci-integrations/1.1-overview.md) for
the full architecture and security model.

| Folder | What | Driven by |
|---|---|---|
| `crd-path/` | `CIIntegration` custom resource (`ciIntegrationInstances` or a raw CR), the scheduled reconciler and its RBAC | A CronJob, independent of `helm upgrade` |
| `exec-access-rbac/` | The `ServiceAccount` the one-shot package-access and git-pull Helm hook Jobs run as | `packageReadAccess`, `packageWriteAccess` or `gitPullAccess` enabled |
| `shared-package-access/client-secret/` | `packageReadAccess`/`packageWriteAccess`: general, not repo-scoped package read/write via Keycloak clients | Helm hooks |

An older mechanism, a `ciIntegrations` values list with one Helm hook Job per step, has been removed together with the
sibling `itl-forgejo-signed-jwt` chart that served it and the per-repo `github-oidc` package-read Jobs. How an
audience reaches a workflow is described in
[docs/1-ci-integrations/1.12-audience-distribution.md](../../../../docs/1-ci-integrations/1.12-audience-distribution.md).
