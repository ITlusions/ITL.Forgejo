# itl-forgejo-signed-jwt

Separate chart (split out of `itl-forgejo` on 2026-12-05) for the one piece of `signed-jwt`
CI-auth support that has **zero code overlap** with the main chart's CRD/reconciler: the
`ciIntegrations` values-list path's certificate-install Job. It's genuinely standalone - no
`pods/exec`, no RBAC at all, just two mounted Secrets and a call to Keycloak's own Admin REST
API.

## What stayed in `itl-forgejo`, and why

`signed-jwt` is also a `CIIntegration` CRD `authStrategy` value, handled by `SignedJwtStrategy`
in `scripts/ci-integrations/crd-path/reconcile_ci_integrations.py` - that class shares helper
functions (`ensure_bot_account`, `ensure_keycloak_client`, `ensure_authorized_integration`, ...)
with `ClientSecretStrategy`/`GithubOidcStrategy`/`ForgejoOidcStrategy` in the **same** file,
dispatched off the **same** CRD's `authStrategy` enum. Pulling that out cleanly would mean
forking the CRD into its own kind or duplicating those helpers into a second copy - not worth
it for a strategy with zero live users today. The `mtls` strategy is in the same boat, except
it has no real implementation at all (just a `NotImplementedError` stub) - nothing to move.

So: this chart only covers signed-jwt via the **`ciIntegrations` list** (the older, Helm-hook
onboarding mechanism - see the main chart's `docs/1-ci-integrations/1.3-onboarding-values.md`).
A `CIIntegration` CRD entry (the newer mechanism) with `authStrategy: signed-jwt` is still
handled entirely inside `itl-forgejo`.

## What this buys (signed-jwt itself)

Instead of a shared Keycloak client secret, CI holds a **private key** that never travels over
the network - each token request signs a short-lived JWT assertion locally
(`client_assertion_type=...jwt-bearer`) instead of sending a secret. The private key never
reaches this cluster: CI generates its own keypair and gives this chart only the certificate
(PEM), via a pre-existing Secret named in `ciIntegrations[].signedJwt.certSecretName`. Full
writeup: `itl-forgejo`'s `docs/1-ci-integrations/1.9-signed-jwt-auth.md`.

## Deploying this chart

Requires `itl-forgejo` (Forgejo + Keycloak) already deployed. Pass it the **exact same**
`ciIntegrations` list and `ciIntegrationDefaults` you give the main chart - see the comment at
the top of `values.yaml`. Entries without `authStrategy: signed-jwt` are harmless no-ops here.

## File

| hook-weight | File | Does |
|---|---|---|
| 8 | `signed-jwt-cert.yaml` | Per entry with `authStrategy: signed-jwt`: installs that entry's certificate into Keycloak's `jwt.credential` slot via the Admin REST API's `upload-certificate` endpoint. Script: `scripts/set_signed_jwt_cert.py`. |

## Gotcha: the CRD can't do this itself

`itl-forgejo`'s `values-list/shared/keycloak-client.yaml` sets `auth.method: client-jwt` on the
`KeycloakOIDCClient` CRD for a signed-jwt entry, and that correctly sets
`clientAuthenticatorType` - but the CRD's `auth.certificate` field does **not** actually install
the certificate (confirmed live; same class of gap as other CRD fields in that chart). This
Job's direct Admin REST API call is the only path confirmed to work. Expected cert Secret key is
`tls.crt` by default (override via `signedJwt.certSecretKey`).
