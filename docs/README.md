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
- [1.9 - CI authentication strategies beyond client-secret](1-ci-integrations/1.9-signed-jwt-auth.md) -
  every `authStrategy` alternative to the default stored client secret: `signed-jwt`
  (live-verified, available today), `mtls` (documented, blocked by a confirmed ingress
  prerequisite), and the external-OIDC family `github-oidc`/`forgejo-oidc` (Forgejo trusts an
  external issuer directly, no Keycloak/cert/secret) - see that page for each strategy's current
  status, dependencies, and a side-by-side comparison.
- [1.10 - GitHub webhook automation](1-ci-integrations/1.10-github-webhook-automation.md) -
  feature-flagged (`githubWebhookAutomation`): GitHub POSTs a `repository` event on new-repo
  creation, this chart auto-applies the `CIIntegration` CR for it, and the same webhook gets
  installed in GitHub automatically on `helm upgrade`. Covers both `authMode`s, including why
  `github-app` is the closest real answer to "secretless".
- [1.11 - External OIDC (GitLab)](1-ci-integrations/1.11-external-oidc.md) - `authStrategy:
  external-oidc`: a GitLab project publishes without any stored secret, using its own ID token.
  Operator guide: allow-list, what to hand to the other party, and what is not verified yet.
- [1.12 - Audience distribution](1-ci-integrations/1.12-audience-distribution.md) - how a new audience reaches the
  workflows: push (the reconciler writes GitHub variables, live) and pull (the runner asks at run time, design only).
- [1.13 - Reconciler improvements](1-ci-integrations/1.13-reconciler-improvements.md) - what runs today and what was
  already tightened, then proposals: act only on change (fingerprints and a drift interval), scope the work per step,
  and one controller instead of several CronJobs, with the trade-offs and a suggested order.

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
- [2.6 - Account provisioning](2-chart-resources/2.6-account-provisioning.md) - the admin
  account and each reconciler's own dedicated service account, and why there are three now
  instead of one shared admin.

## 3 - Actions runner

Running a fixed, Docker-in-Docker-based pool of `forgejo-runner` instances so Forgejo's own
Actions feature can actually execute workflows (distinct from topic 1, which is GitHub Actions
publishing *to* this instance).

- [3.1 - Overview](3-actions-runner/3.1-overview.md) - how it works, why a Kubernetes
  per-job-pod design was tried first and found unsupported, the resulting resources, and known
  limitations (no autoscaling, no persistent registration state).

## 4 - Org RBAC

Standard per-org RBAC (admins/contributors/viewers, mapped from Keycloak groups to Forgejo
teams), reconciled on a schedule - same CRD/CronJob shape as topic 1, for "every org should
have these three tiers" instead of per-repo CI publish credentials.

- [4.1 - Overview](4-org-rbac/4.1-overview.md) - the `OrgRbac` CRD, the reconciler, the
  `simple`/`advanced` profiles, `members:` semantics.
- [4.2 - Keycloak governance](4-org-rbac/4.2-keycloak-governance.md) - how this chart's groups/
  roles fit the cluster-wide model documented in `ITL.K8s`.

## 5 - Exec hardening

Why `pods/exec`, not either Forgejo account's `is_admin` flag, is the real privilege boundary
for both reconcilers, and the three implemented strategies for narrowing it.

- [5.1 - Overview](5-exec-hardening/5.1-overview.md) - `shim` (deployed default, no external
  dependency), `kyverno` (a `ClusterPolicy`, live-tested alternative), `tetragon` (an
  observability tripwire layered on top of either, not a substitute for them).

## 6 - Image pull credential

- [6.1 - The OIDC strategy](6-image-pull/6.1-oidc-strategy.md) - three distinct trust models
  for `imagePullCredential.strategy: oidc`, not just named options: kubelet-native workload
  identity (blocked, needs a node-level plugin), workload identity federation via this
  cluster's own ServiceAccount-token issuer (architecturally sound, blocked by one missing RBAC
  grant, not yet applied), and OAuth2 client credentials via Keycloak (implemented, live today).
- [6.2 - Package-type audit label](6-image-pull/6.2-package-type-audit-label.md) - a cosmetic
  `package_type_audit` claim on the same token, explicitly NOT an access restriction (Forgejo
  has no per-package-type scope at all) - purely so a later audit can see what a token was
  issued for.

## 7 - CI portal

- [7.1 - Overview](7-ci-portal/7.1-overview.md) - the Flask portal (`src/`) behind `control.git.itlusions.com`: GitHub App
  webhook and `/setup`, the `/manage` pages, the resources in `templates/ci-portal/`, and how a new image version is
  deployed.
- [7.2 - UI reference](7-ci-portal/7.2-ui-reference.md) - every screen, dialog and action of the proposed portal UI with
  screenshots: entry and setup, dashboard and portal pages, integrations, runners, identity, pipelines, and all dialogs and
  flyouts. Sample data, not the running portal.
- [7.3 - Pipelines](7-ci-portal/7.3-pipelines.md) - the Pipelines page: workflows per repo, central sources, versions and ref statuses
- [7.4 - Design parity](7-ci-portal/7.4-design-parity.md) - what the portal implements of the artboards, what is deliberately different and what is needed to close the rest.
- [7.5 - Cluster trust](7-ci-portal/7.5-cluster-trust.md) - the opt-in Apply to cluster flow that adds the GitHub Actions OIDC issuer to the Talos kube-apiserver
  authentication config: trust boundaries, Keycloak group, the talosconfig Secret, observe -> plan -> apply, break-glass rollback.
- [7.9 - Open points](7-ci-portal/7.9-open-points.md) - what is not finished, not verified or waiting on a decision, per feature.
- [ci-portal-publishing.md](ci-portal-publishing.md) - how the portal image is built and published, the branching rules,
  version and base version, and reproducible builds.
## Other

- [github-mirror-sync-plan.md](github-mirror-sync-plan.md) - plan for mirroring/syncing with
  GitHub (unrelated to the CI integrations above).

## Cluster-operational docs live elsewhere

This `docs/` folder is chart-internal reference - what this chart renders and why. For
audience-oriented, task-focused documentation on actually *using* or *operating* this
deployment (a user guide, a developer guide, a platform-admin guide with a troubleshooting
playbook, and short how-to recipes), see `ITL.K8s`'s own
[`docs/7-applications/7.1-forgejo/`](https://github.com/ITlusions/ITL.K8s/tree/main/docs/7-applications/7.1-forgejo) -
deliberately not duplicated here.
