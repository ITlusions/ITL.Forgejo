#!/bin/sh
# Ensures the entry's org team (package-write) exists and the bot is a member - see README.md.
set -eu

ADMIN_USER="$(cat /var/run/secrets/creds/username)"
ADMIN_PASS="$(cat /var/run/secrets/creds/password)"

echo "waiting for forgejo API..."
for i in $(seq 1 30); do
  if curl -sf -u "$ADMIN_USER:$ADMIN_PASS" "$BASE/api/v1/user" > /dev/null; then
    break
  fi
  sleep 5
done

echo "looking up team $TEAM in org $ORG"
team_id=$(curl -sf -u "$ADMIN_USER:$ADMIN_PASS" "$BASE/api/v1/orgs/$ORG/teams?limit=50" \
  | grep -o "\"id\":[0-9]*,\"name\":\"$TEAM\"" | grep -o '^"id":[0-9]*' | grep -o '[0-9]*' || true)

if [ -z "$team_id" ]; then
  echo "creating team $TEAM (repo.packages: write)"
  team_id=$(curl -sf -u "$ADMIN_USER:$ADMIN_PASS" -X POST "$BASE/api/v1/orgs/$ORG/teams" \
    -H "Content-Type: application/json" \
    -d '{"name":"'"$TEAM"'","permission":"read","includes_all_repositories":true,"units_map":{"repo.packages":"write"}}' \
    | grep -o '"id":[0-9]*' | head -1 | grep -o '[0-9]*')
else
  echo "  team already exists (id $team_id)"
fi

echo "ensuring $USER is a member of team $team_id"
curl -sf -u "$ADMIN_USER:$ADMIN_PASS" -X PUT "$BASE/api/v1/teams/$team_id/members/$USER"
echo "  done"
