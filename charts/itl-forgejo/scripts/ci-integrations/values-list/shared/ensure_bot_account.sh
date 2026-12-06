#!/bin/sh
# Ensures a Forgejo bot account exists for one ciIntegrations entry - see README.md.
set -eu

if kubectl exec -n "$FORGEJO_NAMESPACE" "deploy/$FORGEJO_DEPLOYMENT" -- \
     forgejo admin user list | awk 'NR>1 {print $2}' | grep -qx "$USERNAME"; then
  echo "Forgejo account $USERNAME already exists, skipping"
else
  kubectl exec -n "$FORGEJO_NAMESPACE" "deploy/$FORGEJO_DEPLOYMENT" -- \
    forgejo admin user create \
      --username "$USERNAME" \
      --email "$USERNAME@itlusions.com" \
      --random-password --must-change-password=false
  echo "Created Forgejo account $USERNAME (its generated password is never used - this account only ever authenticates via the Authorized Integration)"
fi
