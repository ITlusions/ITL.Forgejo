# Docs index

Deeper write-ups than fit in the top-level [README.md](../README.md), numbered by topic.

## 1 - CI integrations

Publishing packages from GitHub Actions to this Forgejo instance's package registry via
short-lived Keycloak tokens instead of a static credential.

- [1.1 - Overview](1-ci-integrations/1.1-overview.md) - what this is, the components, the
  token flow, and the two onboarding mechanisms.
- [1.2 - Security model](1-ci-integrations/1.2-security.md) - exactly what's enforced, where,
  why, the Keycloak admin-credential setup, and provenance tracking.
- [1.3 - Onboarding via the values.yaml list](1-ci-integrations/1.3-onboarding-values.md) -
  the original mechanism: one `ciIntegrations` entry + `helm upgrade`.
- [1.4 - Onboarding via the CRD](1-ci-integrations/1.4-onboarding-crd.md) - the newer
  mechanism: one `CIIntegration` custom resource, no `helm upgrade` required.
- [1.5 - Reconciler internals](1-ci-integrations/1.5-reconciler-internals.md) - how the CRD
  path's scheduled reconciler actually works, step by step.
- [1.6 - GitHub automation](1-ci-integrations/1.6-github-automation.md) - the opt-in
  `configureGithub` flag that sets GitHub secrets via the `gh` CLI.
- [1.7 - Access control](1-ci-integrations/1.7-access-control.md) - who can create a
  `CIIntegration`, and why that's locked down separately from this namespace's other RBAC.
- [1.8 - Operations and troubleshooting](1-ci-integrations/1.8-operations.md) - rotating
  credentials, reading logs, forcing a re-run, known rough edges.

## 2 - Chart resources

What every resource in `charts/itl-forgejo/templates/` actually is, where it lives, and what
gates it - a reference, not a how-to (see topic 1 above for that).

- [2.1 - Overview](2-chart-resources/2.1-overview.md) - every template file at a glance, with
  links to the detail pages below.
- [2.2 - Core Forgejo wiring](2-chart-resources/2.2-core-forgejo.md) - admin secret, Postgres,
  Redis, the custom homepage, org seeding.
- [2.3 - OIDC / Keycloak login](2-chart-resources/2.3-oidc-login.md) - Forgejo's own SSO login.
- [2.4 - Ingress and redirects](2-chart-resources/2.4-ingress-redirects.md) - the
  canonical-host redirect Middlewares and Ingress.
- [2.5 - CI integrations](2-chart-resources/2.5-ci-integrations.md) - every resource behind
  both onboarding paths.

## 3 - Actions runner

Running a fixed, Docker-in-Docker-based pool of `forgejo-runner` instances so Forgejo's own
Actions feature can actually execute workflows (distinct from topic 1, which is GitHub Actions
publishing *to* this instance).

- [3.1 - Overview](3-actions-runner/3.1-overview.md) - how it works, why a Kubernetes
  per-job-pod design was tried first and found unsupported, the resulting resources, and known
  limitations (no autoscaling, no persistent registration state).

## Other

- [github-mirror-sync-plan.md](github-mirror-sync-plan.md) - plan for mirroring/syncing with
  GitHub (unrelated to the CI integrations above).
