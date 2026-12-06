#!/bin/sh
# Ensures the Forgejo admin account for forgejo-admin-secret actually exists - see README.md.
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
      --email "$EMAIL" \
      --password "$PASSWORD" --must-change-password=false --admin \
      --fullname "ITlusions Forgejo admin (service account)"
  echo "Created Forgejo account $USERNAME"
fi
