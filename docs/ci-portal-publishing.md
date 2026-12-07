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
| `main` push | push `0.1.3`, tag and release `ci-portal/v0.1.3`, retag the image to `v0.1.3`, create the GitHub release |

Used from ITL.Github: `_managed-detect-version`, `_managed-ci-docker` (now also installs a plain
`requirements.txt` app, and pushes to Forgejo with GitHub OIDC when `forgejo-oidc-audience` is set),
`_managed-auto-tag`, `_managed-docker-retag` (same OIDC option) and `_managed-release-gh`. The OIDC
login is the new composite action `forgejo-oidc-login`. The `ci` and `docker` jobs are pinned to ITL.Github `v0.2.40`, the first release with these inputs.

The shared detect-version workflow treats only the branch `main` as a release, so this repo's
release branch is `main`.






## Version and base version

The image version comes from the shared `_managed-detect-version` workflow, the release tag from `_managed-auto-tag`.
Both read the base version from the Dockerfile, the line `ARG BASE_VERSION=0.2.0`. There is no metadata file.

- `BASE_VERSION` higher than the latest release or tag: the base wins and is used as it stands.
- No usable base (no ARG, or an invalid value): never an error. The latest release decides.
- No release either: the version starts at `0.1.0`.

To start a new minor or major version, raise `BASE_VERSION` in the Dockerfile. The version and commit are passed to the
image as build arguments (`VERSION`, `VCS_REF`). They become the OCI labels `org.opencontainers.image.version` and
`.revision`, the environment variables `APP_VERSION` and `APP_REVISION`, the portal footer, and the in-cluster endpoint
`/version`. A local `docker build` without arguments reports `<BASE_VERSION>-dev`.
## Reproducible builds

The base image is pinned by digest and the Python dependencies by `requirements.lock` (exact versions and hashes,
installed with `--require-hashes`). After changing `requirements.txt`, regenerate the lock on the same Alpine and Python
as the image:

```bash
docker run --rm -v "$PWD:/work" -w /work alpine:3.22 sh -c \
  'apk add --no-cache python3 py3-pip && pip install --break-system-packages pip-tools && \
   python3 -m piptools compile --generate-hashes --strip-extras --allow-unsafe -o requirements.lock requirements.txt'
```

