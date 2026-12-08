# Base version of the image: the pipeline reads this default as the version floor (see the shared
# detect-version and auto-tag workflows). If it is higher than the latest release, it wins.
ARG BASE_VERSION=0.2.0

# Base pinned by digest so a build is reproducible. Dependabot updates the digest.
ARG ALPINE=alpine:3.22@sha256:49340b346798875b5592e5d420241f2f9cfba5f47e62ebb1446a1b34734e898f

# Build stage: install dependencies into a plain directory using the same Alpine release and
# Python as the runtime stage, so the musl wheels load there unchanged.
FROM ${ALPINE} AS build

RUN apk add --no-cache "python3~=3.12" py3-pip
# requirements.lock is generated from requirements.txt with pip-compile (exact versions and hashes).
COPY requirements.lock /tmp/requirements.lock
RUN pip install --no-cache-dir --break-system-packages --require-hashes --target /deps -r /tmp/requirements.lock \
    && find /deps -type d \( -name __pycache__ -o -name tests -o -name test -o -name docs -o -name examples \) -prune -exec rm -rf {} + \
    && find /deps -type f \( -name '*.pyi' -o -name 'py.typed' -o -name '*.pyx' -o -name '*.pxd' -o -name '*.c' -o -name '*.h' \) -delete \
    && rm -rf /deps/bin

COPY ./src /app

# Runtime: Alpine plus the Python interpreter only. No pip, no package manager at run time,
# and a non-root user.
FROM ${ALPINE}

# Set by the pipeline; "dev" and "unknown" mark a local build.
ARG BASE_VERSION
ARG VERSION=${BASE_VERSION}-dev
ARG VCS_REF=unknown

LABEL org.opencontainers.image.title="ci-portal" \
      org.opencontainers.image.description="CI onboarding portal for the sovereign Forgejo platform" \
      org.opencontainers.image.source="https://github.com/ITlusions/ITL.Forgejo" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${VCS_REF}"

RUN apk add --no-cache "python3~=3.12" ca-certificates-bundle \
    && apk del --no-cache apk-tools 2>/dev/null || true \
    && adduser -D -H -u 10001 -s /sbin/nologin portal

ENV PYTHONPATH=/deps \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOME=/tmp \
    APP_VERSION=${VERSION} \
    APP_REVISION=${VCS_REF}

COPY --from=build /deps /deps
# talosctl for the cluster-trust applier (python3 -m applier, see docs/7-ci-portal/7.5-cluster-trust.md).
# Pinned by tag, not digest, on purpose: the tag is the Talos release the cluster runs (v1.14.4), so a
# version bump is one visible line, and the upstream image is a scratch image holding only /talosctl.
# Inert without credentials: the portal pod mounts no talosconfig, so the binary cannot reach any node;
# only the applier CronJob mounts one. It adds a static binary and nothing else, and the image stays non-root.
COPY --from=ghcr.io/siderolabs/talosctl:v1.14.4 /talosctl /usr/local/bin/talosctl
COPY --from=build /app /app
WORKDIR /app
USER 10001

EXPOSE 8080

# One worker on purpose: the audit lock and the package-scan cache live in process memory.
# Concurrency comes from threads, which suits the blocking Kubernetes/GitHub/Forgejo calls.
# Probe /healthz with an httpGet probe from Kubernetes (the image has no curl).
ENTRYPOINT ["python3", "-m", "gunicorn", "-b", "0.0.0.0:8080", "--workers", "1", "--threads", "8", "--access-logfile", "-", "--forwarded-allow-ips", "*", "main:app"]

