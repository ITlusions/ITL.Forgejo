#!/bin/sh
# Ensures one reconciler's own dedicated Forgejo admin account exists - see README.md.
set -eu

USERNAME="$(cat /var/run/secrets/creds/username)"
PASSWORD="$(cat /var/run/secrets/creds/password)"

if kubectl exec -n "$FORGEJO_NAMESPACE" "deploy/$FORGEJO_DEPLOYMENT" -- \
     forgejo admin user list | awk 'NR>1 {print $2}' | grep -qx "$USERNAME"; then
  echo "Forgejo account $USERNAME already exists, skipping"
else
  kubectl exec -n "$FORGEJO_NAMESPACE" "deploy/$FORGEJO_DEPLOYMENT" -- \
    forgejo admin user create \
      --username "$USERNAME" \
      --email "$USERNAME@itlusions.com" \
      --password "$PASSWORD" --must-change-password=false --admin \
      --fullname "$FULLNAME"
  echo "Created Forgejo account $USERNAME"
fi
