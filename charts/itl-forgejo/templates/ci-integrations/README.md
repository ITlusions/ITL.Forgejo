# templates/ci-integrations

Renders the two onboarding mechanisms for **ITlusions Trusted OIDC Publishers/Consumers** - see
[docs/1-ci-integrations/1.1-overview.md](../../../../docs/1-ci-integrations/1.1-overview.md) for
the full architecture and security model.

| Folder | Mechanism | Driven by |
|---|---|---|
| `values-list/shared/` | `ciIntegrations` list in `values.yaml` | Helm post-install/post-upgrade hooks (one Job per step, hook-weight ordered) |
| `crd-path/` | `CIIntegration` custom resource (`ciIntegrationInstances` or a raw CR) - also where `authStrategy: signed-jwt` and the (unimplemented) `mtls` stub live, in the shared reconciler | A scheduled CronJob reconciler, independent of `helm upgrade` |
| `shared-package-access/client-secret/` | `packageReadAccess`/`packageWriteAccess` - general, not-repo-scoped package read/write via Keycloak clients | Helm hooks |
| `shared-package-access/github-oidc/` | Secretless `packages.read`, one Authorized Integration per repo, via GitHub Actions' ambient OIDC | Helm hooks |

Both top-level mechanisms (`values-list/` and `crd-path/`) reach the same end state - a Forgejo
bot account, a Keycloak client, org/team membership, a Forgejo Authorized Integration, and a
Keycloak audience mapper - just via different triggers. See each subfolder's own `README.md`
for the file-by-file detail, and `docs/1-ci-integrations/1.3`/`1.4` for when to pick which.

**`authStrategy: signed-jwt` on the `values-list` (`ciIntegrations`) path lives in a separate
chart**, `itl-forgejo-signed-jwt` (sibling chart, same repo) - split out 2026-12-05 because it's
the one piece of signed-jwt support with zero code overlap with this chart's CRD/reconciler.
See that chart's own `README.md` for why, and what's required to deploy it alongside this one.
