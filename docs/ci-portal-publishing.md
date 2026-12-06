# Publishing the CI portal image

The pipeline in `.github/workflows/build-and-push-portal.yaml` runs lint and tests, builds the image from the
`Dockerfile` in the repo root and pushes it to `git.itlusions.com/itlusions/ci-portal`. It logs in to Forgejo with
GitHub's ambient OIDC token, so no secret is stored anywhere, the same way the ITL.Website workflow does.

This repo's trust on the Forgejo side is the `CIIntegration` `itl-forgejo-ci` (github-oidc, `write:package`),
created with the portal's Re-provision page. Its write audience is
`u:28:6fe6c347-c52d-4d74-8725-72ce13f3b833` (`kubectl get ciintegration itl-forgejo-ci -n forgejo -o jsonpath='{.status.audience}'`),
set as `forgejo-oidc-audience` in the workflow. It identifies the integration and is not a secret.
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


