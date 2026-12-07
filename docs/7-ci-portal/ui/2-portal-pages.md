# 2 - Portal pages

The pages of the app itself, in sidebar order, then the automation page.

## Dashboard

Route `#/home`

![Dashboard](img/s-dashboard.png)

The landing page after sign-in.

| Block | Content |
|---|---|
| Reconciler runs, last 24 h | One bar per run. Green succeeded, red failed, yellow running, orange slower than 1.5x the typical run, blue stalled (still running after 4x). The legend sits under the bars. A link opens the Activity log. |
| Needs attention | The first three problems with a Diagnose link each |
| Integrations / Runners / Identity | A count and a one-line breakdown, each with an Open link |
| Recently onboarded | The newest integrations with their phase |
| Quick links | Re-provision repos, New runner pool, Add identity binding |

| Action | Result |
|---|---|
| Refresh | `Refreshed` toast |
| Edit | Toast saying dashboard editing is not part of the prototype |
| Share | `Link copied` toast |
| Diagnose | Opens that integration's Diagnose section |
| Open (on a count tile) | Opens the integrations, runners or identity page |

## Overview

Route `#/overview`, tabs `#/overview/properties`, `#/overview/attention`, `#/overview/start`

The GitHub App as a resource. The Essentials block at the top is on every tab: App name and ID, status, webhook state, orgs,
last reconcile and default auth strategy.

| Command bar | Result |
|---|---|
| Refresh | `Refreshed` toast |
| Install on orgs | Opens the [GitHub App](#github-app) page |
| Open App on GitHub | Opens the App's settings on GitHub in a new tab |
| Remove configuration | Opens the [Delete App configuration dialog](7-dialogs-and-flyouts.md#delete-github-app-configuration) |
| JSON view (in Essentials) | Opens the JSON dialog with the App |

### Monitoring tab

![Overview, monitoring](img/s-overview-monitoring.png)

Counts of integrations (ready, failed), the time since the last reconcile, the run chart and the first problems with a
Diagnose link.

### Properties tab

![Overview, properties](img/s-overview-properties.png)

Read-only: slug, App ID, owner, webhook path, subscribed events and requested permissions.

### Needs attention tab

![Overview, needs attention](img/s-overview-attention.png)

Every problem across the portal: a failed integration, a 403 or 401 on the registry, an org without the App installed, an
integration waiting for its first reconcile. The row action is Diagnose, Install or Open depending on the problem.

### Get started tab

![Overview, get started](img/s-overview-start.png)

A checklist: create the App, install on all allowed orgs, create a runner pool, add an identity binding. Each item shows
Done or To do. Every item except the first has an Open link to the page that does it.

## Activity log

Route `#/activity`

![Activity log](img/s-activity.png)

Reconciler runs and manual operations for the last 24 hours. Columns: operation, status, time, run name. A status shows
its meaning and how it compares to the baseline: `Running, slow 95s vs 40s baseline`, `Stalled No progress for 6 min`,
`Succeeded 38s vs 40s baseline`, `Failed 22s vs 40s baseline`. The baseline is the median of recent succeeded runs.

| Action | Result |
|---|---|
| Refresh | `Refreshed` toast |
| Export to CSV | `activity.csv exported` toast |

## Access control (IAM)

Route `#/iam`

![Access control](img/s-iam.png)

Who can manage this portal. A table of role assignments: name, type (User, GitHub owner, Team), role (Manager) and scope.
Your own row has no Remove button.

| Action | Result |
|---|---|
| Add manager | Opens the [Add manager panel](7-dialogs-and-flyouts.md#add-manager) |
| Sync GitHub org owners | Adds the org owners as managers. A second click says `Org owners are already in sync` |
| Remove (on a row) | Opens the [Remove manager dialog](7-dialogs-and-flyouts.md#remove-manager) |
| Refresh | `Refreshed` toast |

## Diagnose and solve problems

Route `#/diagnose`

![Diagnose](img/s-diagnose.png)

All problems found across integrations in one list, each with the first failing check as its message and an action.

| Action | Result |
|---|---|
| Run all checks | Re-runs the checks (prototype: a toast) |
| Diagnose | Opens that integration's Diagnose section |
| Install | Opens the GitHub App page to install on the missing org |
| Open | Opens an integration that is still pending |

## Configuration

Route `#/config`

![Configuration](img/s-config.png)

Deployment defaults, read-only: allowed orgs, default auth strategy, default team name, default scope, skip forks, skip
archived and the reconcile interval. The Source column says where each value comes from (the deployment environment).
Individual integrations override these under their own Configuration section.

| Action | Result |
|---|---|
| Show values | Toast explaining the values are not secret and are set in the deployment env |

## GitHub App

Route `#/github-app`

![GitHub App](img/s-github-app.png)

The App's essentials (owner, webhook, events, permissions) and one row per allowed org with its installation state. A
warning banner appears when the self-hosted runners permission is missing, because ARC cannot mint registration tokens
without it.

| Action | Result |
|---|---|
| Install (on a not-installed org) | Marks that org installed, `Installed on <org>` toast |
| Install on checked orgs | Installs on all allowed orgs, `Installed on all allowed orgs` toast |
| Mark as granted | Clears the runner permission banner |
| Delete configuration | Opens the [Delete App configuration dialog](7-dialogs-and-flyouts.md#delete-github-app-configuration) |
| Refresh | `Refreshed` toast |

## Forgejo

Route `#/forgejo`

![Forgejo](img/s-forgejo.png)

Connection checks for the Forgejo instance: reachable, API token valid (and which service account), Actions enabled. A
note says OIDC ID tokens for Actions depend on the Forgejo version and must be verified before relying on `forgejo-oidc`
bindings.

| Action | Result |
|---|---|
| Test connection | `Forgejo reachable` toast (prototype) |

## Webhook deliveries

Route `#/webhooks`

![Webhook deliveries](img/s-webhooks.png)

The events GitHub sent to `/github-webhook`: time, event, repo, result (Onboarded, Rejected, Ignored) and HTTP status.

| Action | Result |
|---|---|
| Redeliver (on a rejected row) | Marks it Onboarded with HTTP 200 and `just now`, `Redelivered` toast |
| View on GitHub | Opens the App's delivery log on GitHub |
| Refresh | `Refreshed` toast |

## Access failures

Route `#/failures`

![Access failures](img/s-failures.png)

Pushes and pulls the registry rejected in the last 24 hours: time, integration, operation, run, error. Typical errors are
`403 permission_denied: write_package` and `401 token audience mismatch`.

| Action | Result |
|---|---|
| Diagnose | Opens that integration's Diagnose section |
| Integration name | Opens the integration |
| Export to CSV | `failures.csv exported` toast |
| Refresh | `Refreshed` toast |

## Audit log

Route `#/audit`

![Audit log](img/s-audit.png)

Changes made through this portal: when, who, action, target. Every change below adds a row at the top with `just now`:
re-provision, edit or delete an integration, grant access, add or remove a manager, delete the App configuration, scale a
pool, create a pool, edit a runner group, reset a token, add, edit or revoke a binding, apply cluster trust.

| Action | Result |
|---|---|
| Export CSV | `audit.csv exported` toast |

## Re-provision

Route `#/reprovision`

![Re-provision](img/s-reprovision.png)

For repos that pre-date the App install, or whose webhook was missed. Repos are grouped by org with a count. A repo that
already has an integration is marked `has integration`, and an archived repo is marked `archived, skipped` and cannot be
selected.

| Action | Result |
|---|---|
| Tick repos | Selects them |
| Re-provision selected | With nothing ticked: `Select at least one repo`. Otherwise queues them: an existing integration goes to Pending with the message `Queued for re-provision`, a repo without one gets a new Pending integration with the default auth. Toast `Re-provisioning n repos. Applies on next reconcile.` |

The same form is available as a side panel from the Integrations page: [Re-provision repositories](7-dialogs-and-flyouts.md#re-provision-repositories).
