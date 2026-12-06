#!/bin/sh
# Creates the Forgejo Authorized Integration for one ciIntegrations entry - see README.md.
set -eu

if kubectl get configmap "$AUDIENCE_CM_NAME" -n "$AUDIENCE_CM_NAMESPACE" >/dev/null 2>&1; then
  echo "ConfigMap $AUDIENCE_CM_NAME already exists; Authorized Integration already created, skipping"
  exit 0
fi

OUTPUT=$(kubectl exec -n "$FORGEJO_NAMESPACE" "deploy/$FORGEJO_DEPLOYMENT" -- \
  forgejo admin user create-authorized-integration \
    --username "$FORGEJO_USERNAME" \
    --name "$INTEGRATION_NAME" \
    --issuer "$ISSUER" \
    --claim-eq "azp=$CLIENT_ID" \
    --scope "$SCOPE")
echo "$OUTPUT"

AUDIENCE=$(echo "$OUTPUT" | sed -n 's/.*"audience": *"\([^"]*\)".*/\1/p')
if [ -z "$AUDIENCE" ]; then
  echo "Could not parse 'audience' from create-authorized-integration output" >&2
  exit 1
fi
kubectl create configmap "$AUDIENCE_CM_NAME" -n "$AUDIENCE_CM_NAMESPACE" --from-literal=audience="$AUDIENCE"
echo "Stored audience in ConfigMap $AUDIENCE_CM_NAMESPACE/$AUDIENCE_CM_NAME"
