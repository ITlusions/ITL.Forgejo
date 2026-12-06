#!/bin/sh
# Fetches act_runner's registration token from Forgejo's admin API and stores it in a Secret.
set -eu

export PATH="/shared:$PATH"
ADMIN_USER="$(cat /var/run/secrets/creds/username)"
ADMIN_PASS="$(cat /var/run/secrets/creds/password)"

if kubectl get secret "$SECRET_NAME" -n "$RUNNER_NAMESPACE" >/dev/null 2>&1; then
  echo "registration token Secret already exists, skipping"
  exit 0
fi

for i in $(seq 1 30); do
  if curl -sf -u "$ADMIN_USER:$ADMIN_PASS" "$FORGEJO_BASE_URL/api/v1/user" > /dev/null; then break; fi
  sleep 5
done

TOKEN=$(curl -sf -u "$ADMIN_USER:$ADMIN_PASS" "$FORGEJO_BASE_URL/api/v1/admin/runners/registration-token" \
  | sed -n 's/.*"token":"\([^"]*\)".*/\1/p')
if [ -z "$TOKEN" ]; then
  echo "could not parse registration token from API response" >&2
  exit 1
fi

kubectl create secret generic "$SECRET_NAME" -n "$RUNNER_NAMESPACE" --from-literal=token="$TOKEN"
echo "stored registration token"
