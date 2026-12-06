# ci-integrations/webhook-receiver

Auto-onboarding for new repos, across one or more GitHub orgs: a **GitHub App**, installed on
each onboarded org, delivers its `repository` event (`action: created`) here; this creates a
default, single-repo `CIIntegration` CR for the new repo. The existing `crd-path` reconciler
(already running on its schedule) then provisions it exactly as it would any manually-created
CR - write **and** companion read Authorized Integrations, no further action from this receiver.

Gated by `ciWebhookReceiver.enabled` (default `false`).

## Files

| File | Does |
|---|---|
| `deployment.yaml` | `ServiceAccount` + `RoleBinding` (to `ci-integration-operator`, for creating/listing `CIIntegration` CRs) + a second, narrower `Role`/`RoleBinding` (for writing the App's own credentials `Secret` - unrelated privilege, kept separate) + a third, narrower `Role`/`RoleBinding` (read-only on `batch/jobs`, for `/manage`'s recent-activity feed - `ci-integration-operator` grants nothing on Jobs) + `ConfigMap` (the script) + `Deployment` + `Service`. |
| `ingress.yaml` | Two `Ingress` resources on the same host, only when `ciWebhookReceiver.ingress.enabled`: one for `/github-webhook` + `/github-app-callback` + `/oauth2` (no middleware - GitHub and oauth2-proxy's own login flow must reach these unimpeded), one for `/setup` and `/manage` (carries the OIDC middlewares - see below). `/healthz` is never exposed on either. |
| `setup-auth.yaml` | The actual gate on `/setup`: a dedicated Keycloak client, an `oauth2-proxy` `Deployment`/`Service`, and the two Traefik `Middleware`s (`forwardAuth` + `errors`) that redirect an unauthenticated request into Keycloak -> the realm's existing GitHub identity provider -> back. Mirrors this cluster's own `svid-demo`/`svid-toggle-demo-authgw` pattern exactly, not a new shape. |
| `network-policy.yaml` | Locks both pods (the receiver and the `authgw`) down to exactly what each needs: DNS, the Kubernetes API server (receiver only, `CiliumNetworkPolicy toEntities: kube-apiserver`), `api.github.com` on 443 (receiver only, `toFQDNs`), Keycloak's own host on 443 (`authgw` only, `toFQDNs`), and - only when `ingress.enabled` - inbound from Traefik on each pod's own port. Everything else, in or out, is denied by default. |

Script: `scripts/ci-integrations/webhook-receiver/github_webhook_receiver.py`.

## Three ways to configure the GitHub App

`/github-webhook` only ever checks one thing: does `githubApp.credentialsSecretName` exist
with the right keys (`app_id`, `client_id`, `client_secret`, `webhook_secret`, `pem`, `slug`)?
It has no idea, and does not care, how that Secret got populated. That gives you three
equally valid paths:

- **Interactive (`/setup`)** - the manifest-flow walkthrough below. Needs
  `ciWebhookReceiver.setupAuth.enabled: true` (the default) if you want it reachable on the
  public Ingress, gated by Keycloak SSO.
- **GUI import** - for when someone else already created the App (another operator, a
  different team, you yourself on github.com directly) and just needs to hand its credentials
  to *this* cluster, without a browser click-through or GitHub login happening here at all.
  Step 2 of `/setup` has an "Already have credentials for this App?" section - paste the six
  values GitHub gave at creation time, submit, done. Still behind the same SSO/manager gate as
  everything else on `/setup`.
- **Direct / managed** - skip `/setup` entirely. Create the GitHub App yourself (by hand in
  GitHub's normal UI, via Terraform, via whatever process your org already uses) and write its
  credentials straight into the Secret:
  ```bash
  kubectl -n forgejo create secret generic ci-github-app-credentials \
    --from-literal=app_id=123456 \
    --from-literal=client_id=Iv1.xxxxxxxxxxxxxxxx \
    --from-literal=client_secret=xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx \
    --from-literal=webhook_secret=xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx \
    --from-literal=slug=the-apps-url-slug \
    --from-file=pem=/path/to/the-app-private-key.pem
  ```
  This is also the shape to use if your secrets are managed externally (External Secrets
  Operator pulling from Vault/1Password/etc., a sealed-secret checked into a GitOps repo, or
  an operator/agent with cluster access applying it directly on your behalf) - point that
  tooling at the same Secret name/keys instead of running the command above by hand.
  Set `ciWebhookReceiver.setupAuth.enabled: false` so the Keycloak client, `oauth2-proxy`, and
  the two Traefik middlewares aren't deployed at all when you're never going to use `/setup` -
  `/setup` then simply isn't exposed on the public Ingress (falls back to port-forward-only,
  same as before this gate existed), while `/github-webhook` and `/github-app-callback` are
  completely unaffected either way. Also pre-seed `ciWebhookReceiver.managers` in values.yaml
  for a fully zero-touch deploy - otherwise the first person to visit `/setup` or `/manage`
  bootstraps in as the first manager, alongside every GitHub org owner the App can already see
  (requires the `members: read` permission below).

## Who's a manager - org owners, teams, and the `members: read` permission

A manager entry in `/manage`'s Managers section is either a person (email or GitHub login) or
a whole GitHub team, written as `team:org/team-slug` - team membership is checked live against
GitHub on every request, so adding or removing someone from the team there takes effect
immediately, no edit needed here. The bootstrap step (the very first authenticated visit, when
no manager list exists yet) seeds every GitHub org owner across `allowedOrgs` automatically,
plus whoever just visited - not just that one person.

This needs the App's `members: read` permission to look anyone up at all (`list_org_owners()`/
`list_team_members()` in `github_webhook_receiver.py`, authenticated via a short-lived JWT the
App signs with its own private key - signed through the `openssl` CLI, already present in this
image, specifically so this never needs a PyJWT/cryptography dependency this stdlib-only image
doesn't have and that would mean new PyPI egress). An App created before this permission
existed in the manifest needs an org admin to approve the permission change on GitHub first
(the same one-time consent GitHub requires for any permission grant) - until then, these
lookups just fail closed (nobody's added, logged, never blocking `/setup`/`/manage`
themselves). Once approved, click "Sync GitHub org owners now" on `/manage` to pick up owners
retroactively, or just wait for the next bootstrap-eligible visit.

The same installation-token mechanism also powers the repo dropdown on `/manage`'s "Re-provision
a repo manually" form (`list_installation_repos()`, via `GET /installation/repositories` -
needs no extra permission beyond having an installation at all) - a free-text repo name was
removed in favor of this, since a typo there used to silently no-op rather than error.

## Setting this up interactively - the GitHub App Manifest flow

No manual OAuth App, no hand-registered org webhook, no copy-pasted credentials. One human
click is unavoidable (GitHub requires it to create an App at all); everything else is
automatic.

1. **Deploy this chart first** with `ciWebhookReceiver.enabled: true` and
   `ciWebhookReceiver.ingress.host` set to a real, DNS-resolvable hostname. The receiver comes
   up with no GitHub App configured yet (`/github-webhook` answers `503` until it is) - that's
   expected.
2. **Open `https://<ingress.host>/setup` in a browser.** This is on the public Ingress, but
   gated behind real Keycloak SSO (`setup-auth.yaml`) - you'll be bounced through Keycloak's
   login (the realm's existing GitHub identity provider broker - "Login with GitHub", nothing
   new registered there) before the page loads at all. It then shows the exact manifest this
   chart's values.yaml produces (name, webhook URL, the single `metadata: read` permission, the
   `repository` event) and one button: **"Review and create on GitHub"**.
3. **Click it.** This POSTs the manifest to
   `https://github.com/organizations/<githubApp.ownerOrg>/settings/apps/new` - GitHub shows its
   own confirmation page with everything pre-filled from the manifest. Review, click **"Create
   GitHub App"**.
4. GitHub redirects to `/github-app-callback?code=...` on this receiver's public Ingress (this
   path carries no auth gate of its own - the one-time `code`, consumed within an hour and
   rate-limited by GitHub, is its protection). This receiver exchanges that code for the App's
   `id`, private key, and webhook secret (`POST api.github.com/app-manifests/{code}/conversions`),
   writes them straight into the `githubApp.credentialsSecretName` Secret, and shows an
   ITlusions-branded confirmation page (same font/color tokens as itl.website's own
   `main.css` - not its full Bootstrap/AOS asset pipeline, pointless weight for a one-time
   admin page) with a direct **"Install the App on GitHub"** button - chaining GitHub's two
   separate human-consent clicks (create, then install) into one guided flow instead of
   leaving "now go find the install page yourself" as a silent gap. Nothing to copy-paste,
   nothing visible in a browser tab to leak.
5. **Click "Install the App on GitHub"** - lands on GitHub's own install page
   (`https://github.com/apps/<app-slug>/installations/new`). Pick the account/org, choose
   "All repositories" (so new repos are covered automatically), confirm. For every
   *additional* org in `ciWebhookReceiver.allowedOrgs` beyond the first, the confirmation page
   lists them and that same URL again - GitHub has no API to automate installation itself
   (it's a deliberate, separate consent gate from App creation), so each org still needs its
   own visit, but it's always the same one URL, not a settings page to go hunting for. The
   App is one App either way; installing it on a second org is not a second App.

### Why `/setup` needs its own Ingress resource, not just another path

A Traefik `router.middlewares` annotation applies to the whole `Ingress` resource it's on, not
per-path within one - so `/setup` (which needs the OIDC middlewares) can't live in the same
`Ingress` as `/github-webhook`/`/github-app-callback` (which must stay reachable by GitHub
itself, with neither a browser session nor Basic Auth to present) or `/oauth2/*` (oauth2-proxy's
own login endpoints - gating them behind themselves would be a redirect loop). Hence the split
in `ingress.yaml`.

## Management page - `/manage`

Same Keycloak SSO gate as `/setup` (same Ingress resource, same two Traefik middlewares - not
a second auth mechanism). One page for the things that are actually useful to check or do
day-to-day once this is running:

- **GitHub App status** - configured or not, its `app_id`, and the same install-checklist
  dropdown `/setup` shows (shared via `_install_checklist_html()`), for installing on an org
  added to `allowedOrgs` after the App was created.
- **Current config** - `allowedOrgs`, `defaultAuthStrategy`/`defaultTeamName`/`defaultScope`,
  `skipForks`/`skipArchived` - read-only, straight from this Deployment's own env vars.
- **Every `CIIntegration` CR in the cluster** (`kubectl get ciintegration -A`, not just this
  release's namespace) - client ID, repo, auth strategy, `.status.phase`, last reconcile time,
  with a "View/edit" link into the account detail page below. Only fields the CRD's own
  schema actually has; nothing invented.
- **Account detail/edit** (`/manage/accounts?ns=...&name=...`) - full spec/status for one
  CR, and a form to edit `authStrategy`/`scope`/`teamName`/`configureGithub`/
  `configureForgejo`. Identity-defining fields (`clientId`, `forgejoUsername`, the target
  repo) are deliberately read-only here - editing them would re-point an existing bot/audience
  at a different repo without the reconciler ever migrating the underlying Authorized
  Integration, silently half-migrating things. **CR-driven, same as everything else in this
  file**: saving does a read-modify-`kubectl replace` on the CR's `spec` (not `patch` - the
  `ci-integration-operator` ClusterRole this ServiceAccount is bound to grants `update`, not
  `patch`; `replace` is a PUT, authorized by `update`, so no new RBAC was needed) and the
  change takes effect on `ci-integration-reconciler`'s own next scheduled pass (a polling
  CronJob, confirmed not a watch-based controller) - never instant, and this receiver never
  grants access itself, exactly like the webhook path.
- **"Give this identity access to another repo"** - works for `github-oidc`/`forgejo-oidc`
  (claim-matching, not a dedicated client per repo - one identity can genuinely cover several
  repos there). The account detail page's "Add repo" form folds the CR's existing single
  `spec.repoName` into the plural `spec.repoNames` (mutually exclusive per the CRD) the first
  time a repo is added, keeping what it already covered, then applies via the same
  `patch_ciintegration_spec()` read-modify-`kubectl replace` as every other edit here - same
  CR-driven, not-instant, next-reconciler-pass semantics. `client-secret`/`signed-jwt` are
  unaffected: one dedicated Keycloak client per repo is inherent to those strategies, not a
  schema gap, so the page still points at provisioning a *separate* account for those.
  **Fixed this session, documented here so the history isn't lost**: `crds/ciintegration.yaml`
  already declared `repoNames`/`skipReadAccess` in its schema (added earlier, apparently never
  applied to this live cluster) - but Helm's `crds/` directory is install-only, never updated
  by `helm upgrade`, so the *live* CRD still lacked both fields, and the API server silently
  pruned them from any CR that set them before the reconciler ever saw them. Fixed with a
  direct `kubectl apply -f crds/ciintegration.yaml` (confirmed via `kubectl explain` and a
  dry-run first; all 10 live CRs unaffected, since both fields are optional/additive) - the
  one time this chart's docs explicitly call for that manual step instead of a normal
  `helm upgrade`, per `crds/ciintegration.yaml`'s own top comment.
- **Default access rules** - `allowedOrgs`, `defaultAuthStrategy`/`defaultTeamName`/
  `defaultScope`, `skipForks`/`skipArchived` - **read-only**, straight from this Deployment's
  own env vars (`values.yaml`, needs a redeploy to change). Deliberately NOT made
  live-editable via a new ConfigMap (unlike the Managers list, which has no CR equivalent at
  all) - there is no CR-based "defaults" concept in this CRD: the schema's own per-field
  `default:` only applies when a field is omitted on manual CR creation, and the reconciler
  always reads each CR's own spec, never a shared defaults object. A live-editable defaults
  store would be state the reconciler doesn't consult, so it would lie about taking effect.
- **Manual re-provision** - an org + repo name form that runs the exact same CR-creation
  sequence `/github-webhook` runs on `repository: created` (`provision_repo()`, shared by
  both), for a repo that existed before the App was installed on its org, or whose webhook
  delivery was missed. Idempotent - skips if a CR for that repo already exists. Still checked
  against `allowedOrgs`, same trust boundary as the automatic path, even though this one's
  behind SSO.
- **Recent reconciler activity** - the last 10 runs of the existing
  `ci-integration-reconciler` CronJob (`kubectl get jobs -l app.kubernetes.io/name=ci-
  integration-reconciler`), not an invented event log in this process - a ring buffer here
  would only survive one pod's uptime and wouldn't show what the reconciler itself did on its
  own schedule, which is most of what actually finishes provisioning a CR.
- **Diagnose and test** (on each account's detail page) - for `github-oidc`/`forgejo-oidc`
  accounts, generates a ready-to-run Actions workflow (using that account's real `audience`/
  `readAudience` values) that builds a trivial image, pushes it, pulls it back, pushes and
  pulls a trivial Helm chart too, and times every step - paste it into the real repo and
  dispatch it once. This can't run from the receiver itself: `github-oidc`/`forgejo-oidc`
  deliberately have no stored credential anywhere to borrow (confirmed in
  `reconcile_ci_integrations.py` - "no Keycloak client at all ... no stored secret of any
  kind") - GitHub/Forgejo mint the real token fresh, only inside a genuine Actions run for that
  exact repo. For `client-secret`/`signed-jwt` accounts (a real stored secret), there's no
  automated test yet - use the manual `itlc get-token` + `docker`/`helm` steps in
  `docs/1-ci-integrations/1.10-publishing-artifacts.md`. The generated workflow also flags a
  known, documented Forgejo gotcha (JWKS cache, up to 10 minutes stale after a GitHub key
  rotation) that can cause a one-off transient 401 unrelated to this account's own config.

## What this deliberately does NOT do

- **Does not write anything into the new repo itself.** It can't add
  `.github/workflows/*.yml` with `permissions: id-token: write` and the generated
  `audience`/`FORGEJO_OIDC_AUDIENCE` value without a human-reviewed PR into that repo - "fully
  automatic" stops at the Forgejo/Keycloak trust side. The App's permissions are deliberately
  minimal (`metadata: read` only, nothing it needs to open a PR) - wiring the actual workflow
  file is a separate, still-manual (or separately-automated) step. Extending the App's
  permissions to `contents: write`/`pull_requests: write` and having the reconciler open that
  PR once `.status.readAudience` is populated is a real, buildable next step, not done here.
- **Does not backfill existing repos.** Only fires on genuinely new `repository: created`
  events going forward, in orgs the App is both installed on AND listed in `allowedOrgs`.
- **Does not clean up on repo deletion.** Matches the chart-wide, already-documented gap:
  Forgejo has no delete path for an Authorized Integration at all.
- **Does not provision a separate App per org.** One App, one set of credentials, installed
  independently per org - `allowedOrgs` is this receiver's own safety filter, not a reflection
  of how many times the App had to be created.

## What one `/github-webhook` request does

1. If no GitHub App is configured yet (`/setup` never run) -> `503`, nothing else runs.
2. Verify `X-Hub-Signature-256` (HMAC-SHA256 over the raw body) against the App's own
   `webhook_secret`, read fresh from the mounted Secret on every request (so re-running
   `/setup` - e.g. after deleting the Secret to really replace the App - takes effect without
   restarting this Deployment) - wrong/missing signature -> `401`, nothing else runs.
3. Anything that isn't `X-GitHub-Event: repository` with `action: created`, the wrong org (not
   in `allowedOrgs`), a fork (`skipForks`), or archived (`skipArchived`) -> `200` no-op. GitHub
   never sees a failure for events this is deliberately uninterested in.
4. Derive `clientId`/`forgejoUsername` **mechanically** from the repo name
   (`slugify(repoName) + "-ci"` / `"-ci-bot"`) - deliberately NOT the human-chosen short names
   existing integrations use (e.g. `itl-cli-ci` for repo `ITL.ControlPlane.CLI`). `kubectl get`
   first, skip if that name already exists - a repo someone already onboarded by hand (with
   its own chosen name) is never touched or overwritten.
5. Apply a `CIIntegration` CR with `ciWebhookReceiver.defaultAuthStrategy`/`defaultTeamName`/
   `defaultScope` - single-repo by default, matching the standing recommendation to always
   start single-repo; `repoNames`/org-wide stays a deliberate, manual, rare exception this
   receiver never creates on its own.
