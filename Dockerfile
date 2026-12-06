# Build stage: install dependencies into a plain directory using the same Alpine release and
# Python as the runtime stage, so the musl wheels load there unchanged.
FROM alpine:3.22 AS build

RUN apk add --no-cache python3 py3-pip
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --break-system-packages --target /deps -r /tmp/requirements.txt \
    && find /deps -type d \( -name __pycache__ -o -name tests -o -name test -o -name docs -o -name examples \) -prune -exec rm -rf {} + \
    && find /deps -type f \( -name '*.pyi' -o -name 'py.typed' -o -name '*.pyx' -o -name '*.pxd' -o -name '*.c' -o -name '*.h' \) -delete \
    && rm -rf /deps/bin

COPY ./src /app

# Runtime: Alpine plus the Python interpreter only. No pip, no package manager at run time,
# and a non-root user.
FROM alpine:3.22

RUN apk add --no-cache python3 \
    && apk del --no-cache apk-tools 2>/dev/null || true \
    && adduser -D -H -u 10001 -s /sbin/nologin portal

ENV PYTHONPATH=/deps \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOME=/tmp

COPY --from=build /deps /deps
COPY --from=build /app /app
WORKDIR /app
USER 10001

EXPOSE 8080

# One worker on purpose: the audit lock and the package-scan cache live in process memory.
# Concurrency comes from threads, which suits the blocking Kubernetes/GitHub/Forgejo calls.
# Probe /healthz with an httpGet probe from Kubernetes (the image has no curl).
ENTRYPOINT ["python3", "-m", "gunicorn", "-b", "0.0.0.0:8080", "--workers", "1", "--threads", "8", "--access-logfile", "-", "--forwarded-allow-ips", "*", "main:app"]
