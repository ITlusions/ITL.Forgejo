# 3 - Integrations

A CI integration is one `CIIntegration` resource: the grant that lets a repo's CI publish to the Forgejo registry.

## Integrations list

Route `#/integrations`

![Integrations](img/s-integrations.png)

Columns: name, repo, auth strategy, phase (Ready, Failed, Pending) and last reconcile. Filters: text, phase, auth
(`github-oidc`, `forgejo-oidc`, `token`). Rows have checkboxes.

| Action | Result |
|---|---|
| Re-provision repos | Opens the [Re-provision panel](7-dialogs-and-flyouts.md#re-provision-repositories) |
| Delete | Needs one or more ticked rows. Opens the [Delete integrations dialog](7-dialogs-and-flyouts.md#delete-integrations) |
| Refresh | `Refreshed` toast |
| Name | Opens the integration |
| Filters and checkboxes | See the [shell behaviours](../7.2-ui-reference.md#behaviours-that-apply-everywhere) |

## One integration

Route `#/integrations/<name>` and `#/integrations/<name>/<section>`

Inside an integration the sidebar is replaced by that integration's own menu, and the breadcrumbs gain the integration
name and the section.

| Group | Sections |
|---|---|
| (top) | Overview, Activity log, Access control (IAM), Diagnose and solve problems |
| Settings | Configuration, Repositories, Identity, Properties |
| Monitoring | Access failures |
| Automation | Test workflow |

### Overview

Route `#/integrations/<name>`

![Integration overview](img/s-integration-overview.png)

Essentials (repo, phase, auth, team, scope, last reconcile), a red banner with the failure message and a Diagnose link when
the phase is Failed, and a short list of recent activity.

| Action | Result |
|---|---|
| Refresh | `Refreshed` toast |
| Re-provision | Queues this repo, `<name> queued for re-provision` toast |
| Open repo | Opens the repo on GitHub |
| Delete | Opens the [Delete integration dialog](7-dialogs-and-flyouts.md#delete-integrations). After confirming, returns to the list |
| JSON view | Opens the JSON dialog with the resource and its spec |
| Diagnose (in the banner) | Opens the Diagnose section |

### Activity log

Route `.../activity`

![Integration activity](img/s-integration-activity.png)

The reconciler runs for this integration, with the same status vocabulary and baseline comparison as the portal-wide
[Activity log](2-portal-pages.md#activity-log).

### Access control (IAM)

Route `.../iam`

![Integration IAM](img/s-integration-iam.png)

Role assignments on this integration: repo, identity, auth and access level. Only `github-oidc` and `forgejo-oidc`
identities are listed.

| Action | Result |
|---|---|
| Grant identity | Opens the [Grant access panel](7-dialogs-and-flyouts.md#grant-access) |
| Remove (on a row) | Removes the grant, `Removed` toast |
| Refresh | `Refreshed` toast |

### Diagnose and solve problems

Route `.../diagnose`

![Integration diagnose](img/s-integration-diagnose.png)

A checklist run against this integration: CR phase, OIDC audience set, team exists, App installed on the repo's org, push
(`write:package`) and pull (`read:package`) against the registry. Each check shows the detail it found. A failing check
ends in a suggested fix, for example `Create team ci-publishers in ITlusions, or change teamName under Configuration`.

| Action | Result |
|---|---|
| Run checks | Shows a short `checking` state, then a `Checks complete` toast |
| Open on GitHub | Opens the repo on GitHub |

### Configuration

Route `.../configuration`

![Integration configuration](img/s-integration-configuration.png)

An editable form for the spec: authStrategy, teamName, scope, accessLevel (read, write, admin) and the switches
configureGithub, configureForgejo and skipReadAccess. It patches the spec only. The reconciler CronJob applies the change.

| Action | Result |
|---|---|
| Save | Writes the spec, adds an audit row, `Saved. Applies on the next reconcile.` toast |
| Discard | Resets the form to the saved values |

### Repositories

Route `.../repositories`

![Integration repositories](img/s-integration-repositories.png)

The repos covered by this integration with their access level. The last remaining repo is marked `last repo`. A note says
that adding a second repo switches `spec.repoName` to `spec.repoNames`.

| Action | Result |
|---|---|
| Select repo, Add repo | With nothing selected: `Select a repo first`. Otherwise adds it, `Added <repo>` toast |
| Remove (on a row) | Removes it, `Removed <repo>` toast |
| Refresh | `Refreshed` toast |

### Identity

Route `.../identity`

![Integration identity](img/s-integration-identity.png)

The federated bindings that apply to this integration's repo: binding name, subject, audience and state. The binding name
opens the binding.

| Action | Result |
|---|---|
| Add binding | Opens the [Add a binding panel](7-dialogs-and-flyouts.md#add-or-edit-a-binding) |

### Properties

Route `.../properties`

![Integration properties](img/s-integration-properties.png)

A read-only key and value list of the resource: name, repo, auth, phase, team, scope and repos.

| Action | Result |
|---|---|
| JSON view | Opens the JSON dialog |

### Access failures

Route `.../failures`

![Integration failures](img/s-integration-failures.png)

The registry rejections for this repo: when, operation (docker push, docker pull), run and error.

### Test workflow

Route `.../workflow`

![Integration test workflow](img/s-integration-workflow.png)

A ready-made workflow to save as `.github/workflows/ci-test.yml` in the repo. It requests an ID token with the
integration's audience (`id-token: write`, `runs-on` a self-hosted label) so you can prove the grant works end to end.

| Action | Result |
|---|---|
| Copy | Copies the YAML, `Copied to clipboard` toast |
