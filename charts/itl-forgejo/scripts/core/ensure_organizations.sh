#!/bin/sh
# Ensures every organization listed in orgs.csv exists - see organizations-job.yaml.
set -eu

ADMIN_USER="$(cat /var/run/secrets/creds/username)"
ADMIN_PASS="$(cat /var/run/secrets/creds/password)"

echo "waiting for forgejo API..."
for i in $(seq 1 30); do
  if curl -sf -u "$ADMIN_USER:$ADMIN_PASS" "$FORGEJO_BASE_URL/api/v1/user" > /dev/null; then
    break
  fi
  sleep 5
done

while IFS='|' read -r org_name full_name visibility; do
  [ -z "$org_name" ] && continue
  echo "ensuring org $org_name"
  code=$(curl -s -o /dev/null -w "%{http_code}" -u "$ADMIN_USER:$ADMIN_PASS" "$FORGEJO_BASE_URL/api/v1/orgs/$org_name")
  if [ "$code" = "404" ]; then
    curl -sf -u "$ADMIN_USER:$ADMIN_PASS" -X POST "$FORGEJO_BASE_URL/api/v1/orgs" \
      -H "Content-Type: application/json" \
      -d "{\"username\":\"$org_name\",\"full_name\":\"$full_name\",\"visibility\":\"$visibility\"}"
    echo "  created"
  else
    echo "  already exists (HTTP $code), skipping"
  fi
done < /etc/organizations/orgs.csv
