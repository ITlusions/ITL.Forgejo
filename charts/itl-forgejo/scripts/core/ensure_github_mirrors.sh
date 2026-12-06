#!/bin/sh
# Pull-mirrors every repo listed in repos.csv into TARGET_ORG - see github-mirrors-job.yaml.
set -eu

ADMIN_USER="$(cat /var/run/secrets/admin/username)"
ADMIN_PASS="$(cat /var/run/secrets/admin/password)"
GH_TOKEN=""
if [ -f "/var/run/secrets/github/$GH_TOKEN_KEY" ]; then
  GH_TOKEN="$(cat "/var/run/secrets/github/$GH_TOKEN_KEY")"
fi

echo "waiting for forgejo API..."
for i in $(seq 1 30); do
  if curl -sf -u "$ADMIN_USER:$ADMIN_PASS" "$FORGEJO_BASE_URL/api/v1/user" > /dev/null; then
    break
  fi
  sleep 5
done

failures=0
while IFS=, read -r repo_name is_private; do
  [ -z "$repo_name" ] && continue
  echo "=== $repo_name ==="
  code=$(curl -s -o /dev/null -w "%{http_code}" -u "$ADMIN_USER:$ADMIN_PASS" "$FORGEJO_BASE_URL/api/v1/repos/$TARGET_ORG/$repo_name")
  if [ "$code" = "200" ]; then
    echo "  already mirrored (HTTP $code), skipping"
    continue
  fi
  if [ "$is_private" = "true" ] && [ -z "$GH_TOKEN" ]; then
    echo "  FAILED: $repo_name is private but $GH_TOKEN_SECRET_NAME" >&2
    echo "  does not exist or has no '$GH_TOKEN_KEY' key - create it:" >&2
    echo "  kubectl create secret generic $GH_TOKEN_SECRET_NAME -n $RELEASE_NAMESPACE --from-literal=$GH_TOKEN_KEY='<PAT>'" >&2
    failures=$((failures + 1))
    continue
  fi
  auth_field=""
  if [ -n "$GH_TOKEN" ]; then
    auth_field=",\"auth_token\":\"$GH_TOKEN\""
  fi
  resp=$(curl -s -w "\n%{http_code}" -u "$ADMIN_USER:$ADMIN_PASS" -X POST "$FORGEJO_BASE_URL/api/v1/repos/migrate" \
    -H "Content-Type: application/json" \
    -d "{\"clone_addr\":\"https://github.com/$SOURCE_ORG/$repo_name.git\",\"repo_name\":\"$repo_name\",\"repo_owner\":\"$TARGET_ORG\",\"service\":\"github\",\"mirror\":true,\"mirror_interval\":\"$MIRROR_INTERVAL\",\"private\":$is_private,\"issues\":true,\"pull_requests\":true,\"releases\":true,\"wiki\":true,\"labels\":true,\"milestones\":true$auth_field}")
  status=$(echo "$resp" | tail -1)
  if [ "$status" = "201" ]; then
    echo "  migrated"
  else
    echo "  FAILED (HTTP $status): $(echo "$resp" | head -n -1)" >&2
    failures=$((failures + 1))
  fi
done < /etc/github-mirrors/repos.csv

echo "=== done, $failures failure(s) ==="
if [ "$failures" -gt 0 ]; then
  exit 1
fi
