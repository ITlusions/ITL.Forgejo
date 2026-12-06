#!/bin/sh
# Waits for the dind sidecar, registers this pod as a forgejo-runner, then runs it.
set -eu

echo "waiting for the dind sidecar..."
for i in $(seq 1 30); do
  if wget -q -O /dev/null "http://localhost:2375/_ping" 2>/dev/null; then break; fi
  sleep 2
done

GITEA_RUNNER_REGISTRATION_TOKEN="$(cat /var/run/secrets/creds/token)"
for i in $(seq 1 30); do
  if forgejo-runner register --no-interactive --instance "$GITEA_INSTANCE_URL" \
       --token "$GITEA_RUNNER_REGISTRATION_TOKEN" --name "$GITEA_RUNNER_NAME" \
       --config /config/config.yaml; then
    break
  fi
  sleep 2
done

exec forgejo-runner daemon --config /config/config.yaml
