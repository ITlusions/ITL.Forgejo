# shared-package-access/github-oidc

Secretless `packages.read`, **one Authorized Integration per repo**, via GitHub Actions' own
ambient OIDC token - no Keycloak client at all. Same mechanism and reasoning as the
`github-oidc` `CIIntegration` `authStrategy` (see
[docs/1-ci-integrations/1.9-signed-jwt-auth.md](../../../../../../docs/1-ci-integrations/1.9-signed-jwt-auth.md)).

Narrowed from org-wide (`claim-eq repository_owner=ITlusions`) to per-repo (`claim-eq
repository=<org>/<repo>`) on 2026-12-05 - matching how the publisher side already scopes
`github-oidc` to one exact repo, rather than being broader on the read side than the write side.

## File

| File | Does |
|---|---|
| `package-read-access.yaml` | `packageReadAccess.githubOidc.enabled` - ranges over `ciIntegrationInstances`, and for each entry with `repoProvider: github` renders a one-shot setup `Job` (hook-weight 6) creating that repo's own Authorized Integration and storing its generated `audience` in a per-repo ConfigMap. Script: `scripts/ci-integrations/shared-package-access/github-oidc/setup_package_read_github_oidc.sh`. |

## No separate repo list - derived from `ciIntegrationInstances`

The repos that get secretless read access are exactly the repos already in
`ciIntegrationInstances` (the same list the per-repo CI **publishers** are defined in) with
`repoProvider: github` - not a second, separately-maintained list. A repo that publishes
packages here is assumed to also need to read them in its own CI (e.g. to `pip install` a
sibling package). If a repo ever needs read access without being a publisher, give it its own
`ciIntegrationInstances` entry with no `scope`/team-write intent, or raise that as a case this
folder should handle differently - it doesn't today.

## Why one Job per repo, not the exec-shim

Same pattern/ServiceAccount as `client-secret/package-read-access.yaml`'s own
bot/Authorized-Integration Job, rather than through the exec-shim: this runs once at
install/upgrade time per repo, not on every reconcile, so it doesn't need the shim's narrower,
reconciler-facing allowlist.

## Rendered env-var contract (per repo)

```
USERNAME=<packageReadAccess.botUsername>
ISSUER=<packageReadAccess.githubOidc.issuer>   # https://token.actions.githubusercontent.com
CLAIM_NAME=repository
CLAIM_VALUE=<repoOrg>/<repoName>                # e.g. ITlusions/ITL.ControlPlane.CLI
AUDIENCE_CM_NAME=<release>-<clientId>-package-read-github-oidc-audience
```

Idempotent via the same pattern as the rest of this chart: checks for that repo's own audience
ConfigMap first; if present, the Authorized Integration already exists and the Job is a no-op.

## What this does NOT do

Creating the Authorized Integration only sets up the **Forgejo/trust side**. Each consuming
repo's own GitHub Actions workflow still needs, separately, in that repo:

- `permissions: id-token: write` on the job
- `auth-strategy: github-oidc` on the `publish-python-package` action (or equivalent), with its
  `audience:` input set to the value this Job generated - read it from
  `<release>-<clientId>-package-read-github-oidc-audience` in the Keycloak namespace

`configureGithub: true` on the matching `ciIntegrationInstances` entry (CRD path) writes that value
to the repo's GitHub Actions variables (FORGEJO_OIDC_AUDIENCE) automatically (see
[docs/1-ci-integrations/1.6-github-automation.md](../../../../../../docs/1-ci-integrations/1.6-github-automation.md)) -
off by default here (no GitHub PAT configured via `ciIntegrationDefaults.githubTokenSecretName`),
so today this is a manual step per repo after `helm upgrade`.

