# Publishing the CI portal image

The workflow `.github/workflows/build-and-push-portal.yaml` runs the tests, builds the image from the
`Dockerfile` in the repo root and pushes it to `git.itlusions.com/itlusions/ci-portal`. It logs in
with GitHub's ambient OIDC token (no stored secret), the same way the ITL.Website workflow does.

That needs two things, once:

1. A `CIIntegration` for this repo, so Forgejo trusts its GitHub Actions tokens and grants `write:package`:

   ```yaml
   apiVersion: ci.itl.io/v1alpha1
   kind: CIIntegration
   metadata:
     name: itl-forgejo-ci
     namespace: forgejo
   spec:
     authStrategy: github-oidc
     accessLevel: write
     scope: write:package
     org: ITlusions
     repoOrg: ITlusions
     repoName: ITL.Forgejo
     repoProvider: github
     clientId: itl-forgejo-ci
     forgejoUsername: itl-forgejo-ci-bot
     teamName: ci-publishers
     configureForgejo: false
     configureGithub: false
     skipReadAccess: false
   ```

   The portal creates this automatically for new repositories; this repo existed before it did.

2. The audience of that integration as a repository variable (Settings, Secrets and variables, Variables):
   `FORGEJO_OIDC_AUDIENCE` = the `status.audience` of `itl-forgejo-ci` (it looks like `u:<id>:<uuid>`).
   Read it with `kubectl get ciintegration itl-forgejo-ci -n forgejo -o jsonpath='{.status.audience}'`.
   It identifies the integration and is not a secret.

## Branching and versions

The pipeline (`.github/workflows/build-and-push-portal.yaml`) is a thin caller of the shared workflows
in `ITlusions/ITL.Github`, with the same GitFlow as the Helm and Python packages. No workflow or action
is defined in this repo.

| Branch | Result |
|---|---|
| `feature/**`, `release/**`, `hotfix/**`, pull requests | lint, test, build the image, no push |
| `develop` push | same, then push a dev tag such as `0.1.2-develop.7-abc1234` |
| `main` push | push `0.1.3`, auto-tag `v0.1.3`, retag the image to `v0.1.3`, create the GitHub release |

Used from ITL.Github: `_managed-detect-version`, `_managed-ci-docker` (now also installs a plain
`requirements.txt` app, and pushes to Forgejo with GitHub OIDC when `forgejo-oidc-audience` is set),
`_managed-auto-tag`, `_managed-docker-retag` (same OIDC option) and `_managed-release-gh`. The OIDC
login is the new composite action `forgejo-oidc-login`. The `ci` and `docker` jobs point at `@main`
until that ITL.Github change is released; pin them to the new tag afterwards.

The shared detect-version workflow treats only the branch `main` as a release, so this repo's
release branch must be called `main` (it is `master` today).
