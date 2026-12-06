# ITL.Forgejo

A sovereign Git and package registry platform: self-hosted [Forgejo](https://forgejo.org/) on
Kubernetes, with the tooling around it to onboard CI, control access and publish software packages
without static credentials. Operated in the EU.

What it gives you:

- **Git hosting and package registry** (container, Helm, PyPI and more) on Forgejo, with an in-cluster
  PostgreSQL (CNPG) and Redis.
- **Secretless CI publishing.** GitHub Actions publishes packages with short-lived OIDC tokens
  (GitHub's own token, or Keycloak) instead of a stored credential.
- **A CI onboarding portal** (`src/`, served at `control.git.itlusions.com`): a web app to onboard
  repositories, manage teams and access, discover published and source packages, watch reconciler runs
  and read the audit log. Installable as an app (PWA).
- **Org RBAC, package signing and hardening.** Keycloak groups map to Forgejo teams, signed packages,
  and a narrowed `pods/exec` boundary for the reconcilers.

## Repository layout

| Path | What it is |
|---|---|
| `charts/itl-forgejo/` | Wrapper Helm chart over the official `forgejo-helm` chart (v17.3.3, OCI dependency): values, ingress, CNPG, Redis, reconcilers, the CI portal Deployment (`templates/ci-portal/`) |
| `src/` | The CI onboarding portal: a Flask app (`base/` with `routers`, `views`, `services`, `templates`, `assets`), laid out like `itl.website` |
| `tests/` | Pytest suite for the portal, including reference tests that pin the rendered pages (`tests/snapshots/`) |
| `Dockerfile`, `requirements*.txt` | Alpine image of the portal, one gunicorn worker with threads, non-root |
| `.github/workflows/` | `build-and-push-portal.yaml`, a thin caller of the shared workflows in `ITlusions/ITL.Github` |
| `crds/` | The `CIIntegration` custom resource definition |
| `docs/` | Numbered write-ups, see below |

## The CI portal

`src/` is the portal behind `control.git.itlusions.com`: the GitHub App webhook and `/setup` wizard, and the `/manage`
pages. It is tested, built as its own image and deployed by `templates/ci-portal/`. The Kubernetes calls use the
official client (no `kubectl`).

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
python -m pytest tests -q          # unit and golden tests
python -m ruff check src tests && python -m pyflakes src tests
docker build -t ci-portal .
```

The chart deploys the published image from `templates/ci-portal/` (see [`docs/7-ci-portal/`](docs/7-ci-portal/7.1-overview.md)).
Details on the pipeline and the Forgejo registry login are in [`docs/ci-portal-publishing.md`](docs/ci-portal-publishing.md).

## Branching, versions and releases

GitFlow, the same as the other ITlusions packages: `feature/**` into `develop` into `main`.

| Branch | Pipeline result |
|---|---|
| `feature/**`, pull requests | lint, test, build the image, no push |
| `develop` push | push a dev tag, e.g. `0.1.0-develop.3-d8e5564`, to `git.itlusions.com/itlusions/ci-portal` |
| `main` push | push `0.1.x`, tag `v0.1.x`, retag the image and create the GitHub release |

Versions come from the shared `_managed-*` workflows in `ITlusions/ITL.Github`. The registry login is
GitHub OIDC against the repo's `CIIntegration`, with the audience in the repository variable
`FORGEJO_OIDC_AUDIENCE`.

## Docs

Deeper write-ups live in [`docs/`](docs/README.md), numbered by topic:

- [`docs/1-ci-integrations/`](docs/1-ci-integrations/1.1-overview.md) - GitHub Actions
  publishes packages here via short-lived tokens instead of a static credential, via
  two onboarding paths (a `values.yaml` list, or a `CIIntegration` CRD reconciled on a
  schedule). [1.6](docs/1-ci-integrations/1.6-github-automation.md) covers `configureGithub`, including
  writing the Forgejo audience back to the repo as a GitHub Actions variable.
- [`docs/2-chart-resources/`](docs/2-chart-resources/2.1-overview.md) - what every resource
  this chart renders actually is, where it lives, and what gates it.
- [`docs/3-actions-runner/`](docs/3-actions-runner/3.1-overview.md) - a fixed pool of
  `forgejo-runner` instances so Forgejo's own Actions feature can execute workflows.
- [`docs/4-org-rbac/`](docs/4-org-rbac/4.1-overview.md) - standard per-org RBAC (Keycloak
  groups to Forgejo org/team membership), reconciled on a schedule.
- [`docs/5-exec-hardening/`](docs/5-exec-hardening/5.1-overview.md) - why `pods/exec`, not
  either reconciler's Forgejo account, is the real privilege boundary, and three implemented
  strategies for narrowing it.
- [`docs/6-image-pull/`](docs/6-image-pull/6.1-oidc-strategy.md) - pulling images from the registry
  without a static pull secret.
- [`docs/7-ci-portal/`](docs/7-ci-portal/7.1-overview.md) - the portal, its Helm resources and how a new image is deployed.
- [`docs/ci-portal-publishing.md`](docs/ci-portal-publishing.md) - how the portal image is built and
  published, and the branching rules.
- [`docs/package-signing-verification.md`](docs/package-signing-verification.md) - signing and
  verifying published packages.

## Helm chart

Wrapper chart for self-hosted [Forgejo](https://forgejo.org/), deployed via the official
[`forgejo-helm`](https://code.forgejo.org/forgejo-helm/forgejo-helm) chart as a dependency
(distributed via OCI, not a classic chart repo). This repo holds our values overrides and
cluster-specific wiring (Traefik ingress, cert-manager, in-cluster Postgres and Redis), the same
pattern as `ITL.Gitlab` and `rustdesk-server`.

- Chart: `charts/itl-forgejo` (depends on `forgejo/forgejo` v17.3.3; Forgejo app version
  pinned to `17.0.2` via `forgejo.image.tag`, not this chart's own default, see `values.yaml`)
- Upstream: `oci://code.forgejo.org/forgejo-helm/forgejo` ·
  https://code.forgejo.org/forgejo-helm/forgejo-helm
- Originally published on Codeberg (https://codeberg.org/forgejo-contrib/forgejo-helm), now
  archived there. Active development and the OCI registry moved to code.forgejo.org.
## Not quite deploy-ready

Unlike `gitlab/gitlab`, this chart does **not** hard-require external
services - it falls back to SQLite + in-memory cache/session/queue if left
unconfigured, which is fine for a quick try-out. `values.yaml` here wires
Postgres to an external instance (upstream explicitly says the
in-memory/SQLite defaults are "not recommended for production use"), but
uses **Redis deployed in-cluster by this chart itself**
(`templates/core/redis.yaml`, gated by `redis.enabled`, default `true`) - a
single-replica Deployment+PVC+Service, no external Redis needed. Forgejo's
Redis load (cache/session/queue for one instance) doesn't need HA or a
managed service.

| Need | Source | Values.yaml key |
|---|---|---|
| PostgreSQL | In-cluster CNPG `Cluster`, bundled with this chart (`templates/core/postgres.yaml`) - needs the CNPG operator already installed cluster-wide, see `itl.cnpg/operator` | `postgresql.*` (works out of the box - CNPG auto-creates the `forgejo` db/user and a `forgejo-db-app` Secret, nothing to provision by hand) |
| Redis (cache/session/queue) | In-cluster, bundled with this chart | `redis.*` (works out of the box - nothing to provision) |
| Admin user | Auto-generated on first install: a chart-managed `Secret` + a post-install `Job` that creates the matching Forgejo account (`templates/admin-accounts/admin-account.yaml`) - no manual CLI step, no hand-typed password anywhere | `adminSecret.*` - username defaults to `itl-forgejo-admin-bot` (a dedicated service account, not a personal login), password is random, generated once and kept stable across upgrades |

The DB password is injected via `gitea.additionalConfigFromEnvs` (rendered
as `GITEA__DATABASE__PASSWD`, sourced from CNPG's own `forgejo-db-app`
Secret) - nothing sensitive is in `values.yaml` itself. Postgres is
in-cluster only by design (no ingress/`IngressRouteTCP` for it, reachable
only via the `forgejo-db-rw` ClusterIP service CNPG generates) - the
in-cluster Redis likewise has no auth configured (fine for an
in-cluster-only, unexposed service).

## Prerequisites

- The CNPG operator installed cluster-wide first (see `itl.cnpg/operator`)
  - `templates/core/postgres.yaml` here needs the `Cluster` CRD to exist.
- Traefik ingress controller + cert-manager with a working
  `letsencrypt-issuer` `ClusterIssuer` (already in place cluster-wide,
  same as `itl.website` / `rustdesk-server` / `ITL.Gitlab`)

Nothing else to create by hand - the admin account, the database
credentials, and every reconciler's own dedicated service account are generated
and provisioned automatically on first install.

## Install

```bash
cd charts/itl-forgejo
helm dependency update .
helm upgrade --install forgejo . \
  --namespace forgejo --create-namespace \
  --timeout 600s
```

First install does more than start the Forgejo pod - post-install `Job`s (ordered via Helm
hook weights) create the admin account and the two reconcilers' own accounts, then the
`ci-integration-reconciler` and `org-rbac-reconciler` `CronJob`s start running on their
5-minute schedules (`ciIntegrationController.enabled` / `orgRbacController.enabled`, both
default `true`). With no `ciIntegrationInstances`/`orgRbacInstances`/`ciIntegrations` entries
yet, they have nothing to reconcile and just no-op - add entries to onboard a repo's CI or a
new org (see [`docs/1-ci-integrations/`](docs/1-ci-integrations/1.1-overview.md) and
[`docs/4-org-rbac/`](docs/4-org-rbac/4.1-overview.md)).

`execHardening.enabled: true` / `strategy: "shim"` is the chart default - a small internal
proxy Deployment is the only thing holding `pods/exec` into the Forgejo pod, instead of
granting it directly to both reconcilers (see
[`docs/5-exec-hardening/`](docs/5-exec-hardening/5.1-overview.md) if you want a different
strategy, or none).

## What's overridden vs. upstream defaults

See `charts/itl-forgejo/values.yaml` for the full annotated list - in short:

- `ingress.*` → enabled, `className: itl-traefik` (this cluster's real IngressClass, not the
  default `traefik`), `cert-manager.io/cluster-issuer: letsencrypt-issuer` annotation,
  `git.itlusions.com` only - the 3 other hosts (`git.dev.itlusions.com`, `git.itlusions.nl`,
  `git.dev.itlusions.nl`) 301-redirect here instead of independently serving the same content
  (see `redirectToCanonical.*` and `templates/core/redirect.yaml` /
  [`docs/2-chart-resources/2.4-ingress-redirects.md`](docs/2-chart-resources/2.4-ingress-redirects.md))
- `gitea.config.server.{DOMAIN,ROOT_URL,SSH_DOMAIN}` → matches the ingress host
- `gitea.config.database` → in-cluster CNPG Postgres (see `postgresql.*`
  above); password via `additionalConfigFromEnvs` + CNPG's own Secret, not
  plaintext
- `redis.enabled: true` + `gitea.config.{cache,session,queue}` → points at
  the in-cluster Redis this chart deploys
  (`<release>-redis.<namespace>.svc.cluster.local`, hardcoded assuming
  `helm install forgejo -n forgejo` per the command below - adjust if you
  install under a different release name/namespace)
- `gitea.admin.existingSecret` → `forgejo-admin-secret`
- `persistence.size` → 10Gi (chart default), `storageClass` left to cluster
  default - confirm this is what you want

## Verify after install

```bash
kubectl get pods -n forgejo
kubectl get ingress -n forgejo
kubectl get certificate -n forgejo
kubectl get jobs -n forgejo        # the account-bootstrap Jobs should all be Complete
```

Retrieve the auto-generated admin password:

```bash
kubectl get secret forgejo-admin-secret -n forgejo -o jsonpath="{.data.password}" | base64 --decode
```

Confirm the admin account and both reconcilers' own accounts actually got created (not just
their Secrets):

```bash
kubectl exec -n forgejo deploy/forgejo -- forgejo admin user list
```

## CI package publishing

GitHub Actions can publish packages to this instance's registry via short-lived Keycloak
tokens instead of a static Personal Access Token - see
[`docs/1-ci-integrations/`](docs/1-ci-integrations/1.1-overview.md) for the full picture,
including how to onboard another repo.


