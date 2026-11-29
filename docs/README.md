# Docs index

Deeper write-ups than fit in the top-level [README.md](../README.md), numbered by topic.

## 1 - CI integrations

Publishing packages from GitHub Actions to this Forgejo instance's package registry via
short-lived Keycloak tokens instead of a static credential.

- [1.1 - Overview](1-ci-integrations/1.1-overview.md) - what this is, the components, the
  token flow.
- [1.2 - Security model](1-ci-integrations/1.2-security.md) - exactly what's enforced, where,
  and why.
- [1.3 - Onboarding a new integration](1-ci-integrations/1.3-onboarding.md) - step-by-step for
  adding another GitHub repo/pipeline as a CI publisher.
- [1.4 - Operations and troubleshooting](1-ci-integrations/1.4-operations.md) - rotating
  credentials, reading the Jobs' logs, known rough edges.
- [1.5 - CRD-driven CI integrations](1-ci-integrations/1.5-crd-driven.md) - the alternative,
  zero-`helm-upgrade` path via a `CIIntegration` custom resource and a scheduled reconciler.

## Other

- [github-mirror-sync-plan.md](github-mirror-sync-plan.md) - plan for mirroring/syncing with
  GitHub (unrelated to the CI integrations above).
