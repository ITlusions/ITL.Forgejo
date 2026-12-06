# shared-package-access/client-secret

General-purpose, not-repo-scoped `read:package`/`write:package` access via Keycloak clients -
the pip-install/manual-publish side, as opposed to a per-repo `CIIntegration`. This is
ITlusions **Trusted OIDC Consumers** (read) and its write counterpart - see
[docs/1-ci-integrations/1.2-security.md](../../../../../../docs/1-ci-integrations/1.2-security.md#itlusions-trusted-oidc-consumers)
and [1.1-overview.md](../../../../../../docs/1-ci-integrations/1.1-overview.md) for the
"Trusted Publishers" framing this echoes.

## Files

- **`package-read-access.yaml`** - `packageReadAccess.enabled`
- **`package-write-access.yaml`** - `packageWriteAccess.enabled`, mirrors read exactly but with
  its own dedicated Keycloak clients (see "Why write isn't shared with read" below)

Each file renders, in order: a client-secret `Secret` + two `KeycloakOIDCClient`s, a one-shot
setup Job (bot account + Authorized Integration), a shared-scope mapper Job, and a device-flow
enable Job - all `post-install,post-upgrade` hooks (weights 6/7/7).

## Two Keycloak clients per direction, one shared scope

Two clients exist per direction because `SERVICE_ACCOUNT` (`client_credentials`, needs a
confidential client) and `DIRECT_GRANT`/`DEVICE` for real humans (needs a public client - same
reasoning as the `forgejo` client's own public-client switch) can't coexist on one client - that
split is unavoidable. What **is** consolidated: both clients share **one** optional
client-scope (`scopeName`) carrying a custom claim + audience mapper, matched by exactly **one**
Forgejo Authorized Integration - not one `azp`-keyed integration per client. Both map to the
*same* Forgejo bot account (an Authorized Integration always resolves to one fixed user, so a
human's own Keycloak login ends up acting as the shared bot for package reads/writes - fine for
a credential with no per-identity audit requirement).

`set_packages_read_scope.py` (reused unmodified for write, despite its name - it's generic,
driven entirely by env vars) sets up the shared scope, attaches it as optional on both clients,
and deletes the pre-migration per-client audience mapper to neuter the old `azp`-keyed
Authorized Integrations in place (no CLI delete exists for those). It lives at the chart's
top-level `files/`, not under `files/ci-integrations/`, because it's also shared with
`templates/oidc/git-pull-access.yaml`.

## Why write isn't shared with read

Per 1.2's "going forward" rule: sharing within a resource is the default, but a specific action
can get its own dedicated client when its risk profile warrants isolation - this is the given
example (a compromised read-only credential shouldn't also grant write). Write *does* share the
same Forgejo bot account as read - safe, because the Authorized Integration's own `--scope` flag
is what Forgejo actually enforces (the bot has no team/org membership of its own at all), not
the bot's own permissions.

## Known Keycloak Operator gap: DEVICE flow

`loginFlows: ["DIRECT_GRANT", "DEVICE"]` on the human client reconciles cleanly via the CRD but
never actually enables `oauth2.device.authorization.grant.enabled` - confirmed live, same issue
as the `forgejo` client originally hit. `enable_device_flow.py` automates the missing PUT so
this doesn't need a second manual fix per new DEVICE-flow client.

## Rendered env-var contract (write path's scope-mapper Job)

```
CI_CLIENT_ID=<packageWriteAccess.ciClientId>
HUMAN_CLIENT_ID=<packageWriteAccess.humanClientId>
SCOPE_NAME=<packageWriteAccess.scopeName>
CLAIM_NAME / CLAIM_VALUE=<packageWriteAccess.claimName/claimValue>
AUDIENCE_CLAIM_VALUE=$(cat /audience/audience)   # from the <release>-package-write-shared-audience ConfigMap
```
