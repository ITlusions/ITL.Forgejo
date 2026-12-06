#!/bin/sh
# One-shot setup for a secretless packages.read Authorized Integration, single-repo/multi-repo/
# org-wide depending on which env vars are set by the caller - see README.md.
# CLAIM_FLAG defaults to --claim-eq (single-repo/org-wide); the per-repo-list caller sets it to
# --claim-in instead - same mechanism as the CRD-path reconciler's _OidcStrategy.
set -eu
CLAIM_FLAG="${CLAIM_FLAG:---claim-eq}"

if kubectl get configmap "$AUDIENCE_CM_NAME" -n "$KC_NS" >/dev/null 2>&1; then
  echo "ConfigMap $AUDIENCE_CM_NAME already exists; github-oidc Authorized Integration already created, skipping"
else
  OUTPUT=$(kubectl exec -n "$NS" "deploy/$RELEASE" -- \
    forgejo admin user create-authorized-integration \
      --username "$USERNAME" \
      --name "packageReadAccess via GitHub Actions OIDC ($CLAIM_VALUE)" \
      --issuer "$ISSUER" \
      "$CLAIM_FLAG" "$CLAIM_NAME=$CLAIM_VALUE" \
      --scope "read:package")
  echo "$OUTPUT"
  AUDIENCE=$(echo "$OUTPUT" | sed -n 's/.*"audience": *"\([^"]*\)".*/\1/p')
  if [ -z "$AUDIENCE" ]; then
    echo "Could not parse 'audience' from create-authorized-integration output" >&2
    exit 1
  fi
  kubectl create configmap "$AUDIENCE_CM_NAME" -n "$KC_NS" --from-literal=audience="$AUDIENCE"
  echo "Stored github-oidc audience in ConfigMap $KC_NS/$AUDIENCE_CM_NAME"
fi
