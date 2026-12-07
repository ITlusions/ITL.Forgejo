# 7 - Dialogs and flyouts

Every overlay in the portal. Three kinds:

| Kind | Looks like | Used for |
|---|---|---|
| Dialog | A centred box over a dimmed page | Confirming something destructive, or showing read-only text |
| Flyout | A panel that slides in from the right | Forms |
| Popover | A small box under the top bar | Notifications and the account menu (see the [shell](../7.2-ui-reference.md#the-shell)) |

All overlays close with `Escape`, with Cancel, or by clicking the dimmed page. Focus stays inside while they are open. Changing
page closes them. A destructive confirmation never closes on its own: only the confirm button acts.

**Typed confirmation.** The most damaging actions (deleting the App configuration, revoking a binding) disable the confirm
button until you type the resource name.

## Confirmation dialogs

### Delete integrations

![Delete integrations](img/o-dialog-delete-integrations.png)

From the Integrations list (Delete, with rows ticked) or one integration (Delete). Lists the names. Says it removes the
`CIIntegration` CR, that access granted by the reconciler is revoked on its next run, and that this cannot be undone.

| Button | Result |
|---|---|
| Delete | Removes the integrations, audit row `Delete integration`, `Deleted <names>` toast. From an integration page it returns to the list |
| Cancel | Closes |

The title reads `Delete 1 integration?` or `Delete n integrations?` and the names are listed under it.

![Delete one integration](img/o-dialog-delete-integration.png)

### Delete GitHub App configuration

![Delete App](img/o-dialog-delete-app.png)

From Overview (Remove configuration) or the GitHub App page (Delete configuration). Says it deletes the stored credentials from
the cluster, that the App on GitHub is not deleted and that new repos stop onboarding. Requires typing the App slug.

| Button | Result |
|---|---|
| Delete | Disabled until the slug matches. Marks the App not configured, audit row, `Configuration deleted` toast, opens the overview |
| Cancel | Closes |

### Remove manager

![Remove manager](img/o-dialog-remove-manager.png)

From Access control (IAM). Says the person can no longer open this portal or edit integrations.

| Button | Result |
|---|---|
| Remove | Removes the manager, audit row `Remove manager`, `Removed` toast |
| Cancel | Closes |

### Drain runners

![Drain](img/o-dialog-drain.png)

From the Runners tab (Drain, with rows ticked) or one runner. Says each runner finishes its current job, then deregisters, and
that a pool starts a replacement when it falls below its minimum.

| Button | Result |
|---|---|
| Drain | A busy runner becomes Draining. An idle runner is removed immediately and a replacement starts if the pool is below its minimum. `Draining n runners` toast |
| Cancel | Closes |

### Remove runners

![Remove runner](img/o-dialog-remove-runner.png)

From the Runners tab (Remove, with rows ticked) or one runner. Says it deregisters the runner and deletes its pod, and that a
running job is cancelled.

| Button | Result |
|---|---|
| Remove | Deletes the runners, `Removed n runners` toast. From one runner it returns to the Runners tab |
| Cancel | Closes |

### Reset a registration token

![Reset token](img/o-dialog-reset-token.png)

From Runners, Registration, on a Forgejo token row. Says new registrations with the old token stop working and running
runners keep working.

| Button | Result |
|---|---|
| Reset token | Replaces the token (the last four characters change), audit row `Reset registration token`, toast `Token reset. Update runners that register with it.` |
| Cancel | Closes |

### Revoke a binding

![Revoke](img/o-dialog-revoke.png)

From Identity (Revoke, with one row ticked) or one binding. Says it removes the RoleBinding or role mapping for this identity,
that deploys relying on it fail until it is recreated, and shows when it was last used and by which run. Requires typing the
binding name.

| Button | Result |
|---|---|
| Revoke | Disabled until the name matches. Deletes the binding, audit row `Revoke binding`, `Revoked <name>` toast. From one binding it returns to the list |
| Cancel | Closes |

### Apply trust to a cluster

![Apply trust](img/o-dialog-trust-apply.png)

From Identity, Cluster trust. Says it changes the API server configuration and restarts the API server on the named control
plane nodes, one node at a time.

| Button | Result |
|---|---|
| Apply | Marks every issuer Active, marks the cluster's pending bindings Ready, audit row `Apply cluster trust`, `Trust applied on <cluster>` toast |
| Cancel | Closes |

## Read-only dialogs

### Preview authentication config

![Preview config](img/o-dialog-trust-preview.png)

From Identity, Cluster trust (Preview config). Shows the generated `AuthenticationConfiguration` YAML for the chosen cluster:
issuer URL, audiences, claim validation rules and the username mapping. Close with Cancel.

### JSON view

![JSON view](img/o-dialog-json.png)

From the Essentials block of the overview, an integration, a runner or a central source. Shows the underlying resource as
formatted JSON. Close with Cancel.

### Search

![Search](img/o-search.png)

`Ctrl+K` or the top bar search box. See the [shell](../7.2-ui-reference.md#search-dialog).

## Flyouts

### Re-provision repositories

![Re-provision](img/o-flyout-reprovision.png)

From Integrations (Re-provision repos). The same form as the [Re-provision page](2-portal-pages.md#re-provision): repos grouped
by org with checkboxes, `has integration` and `archived, skipped` markers (archived repos cannot be ticked).

| Button | Result |
|---|---|
| Re-provision selected | With nothing ticked: `Select at least one repo`. Otherwise queues the repos, audit row, toast |
| Cancel | Closes |

### Grant access

![Grant access](img/o-flyout-grant.png)

From one integration, Access control (IAM), Grant identity.

| Field | Notes |
|---|---|
| Identity | Another integration or `itl-release-bot`. Required |
| Access | `read` or `write` |

| Button | Result |
|---|---|
| Grant access | With no identity: `Select an identity.` Otherwise adds the grant, audit row, `Access granted. Applies on next reconcile.` toast |
| Cancel | Closes |

### Add manager

![Add manager](img/o-flyout-manager.png)

From Access control (IAM), Add manager.

| Field | Notes |
|---|---|
| Email, GitHub login or org/team | Required. The type is worked out from the text: an address with `@` is a User, a value with `/` or the checkbox ticked is a Team, anything else is a GitHub owner |
| This is a team | Forces the Team type |

| Button | Result |
|---|---|
| Add manager | With an empty field: `Enter an email, login or team.` Otherwise adds the manager, audit row, `Added <name>` toast |
| Cancel | Closes |

### Scale a pool

![Scale](img/o-flyout-scale.png)

From Runners, Pools, Scale. Shows the current replica count.

| Field | Notes |
|---|---|
| Min replicas | 0 to 20 |
| Max replicas | 0 to 20. Min larger than max is rejected with `Min cannot be larger than max.` |

| Button | Result |
|---|---|
| Apply | Sets the range, starts runners if below the new minimum, removes idle runners above the new maximum, audit row `Scale pool`, `Pool <name> set to a to b` toast |
| Cancel | Closes |

### Add or edit a binding

![Add a binding](img/o-flyout-binding-add.png)

From Identity (Add binding), an integration's Identity section, or one binding (Edit, which fills the form and locks the name).
The fields change with the mode and target.

| Field | Notes |
|---|---|
| Mode | Job identity or Runner pod identity |
| Binding name | Lowercase letters, digits and dashes. Must be unique. Locked when editing |
| Issuer | Job mode only: GitHub Actions or Forgejo Actions |
| Repository | Job mode only: a repo with an integration, or a wildcard such as `ITlusions/*` |
| Entity type | Job mode only: Environment, Branch, Tag, Pull request or Any (wildcard) |
| Environment, branch or tag name | Required for those entity types |
| Require runner_environment = self-hosted | Job mode only |
| Allow pull requests from forks | Job mode only |
| Runner pool | Pod mode only: a GitHub pool |
| Subject identifier (generated) | Read-only. Built from the fields above. A wildcard shows a warning banner: every matching repo can assume this identity |
| Audience | Required. Must match what the job requests. **Suggest** fills in a value |
| Target | Kubernetes, Forgejo or GitHub team, or OpenBao |
| Cluster, Namespace, ServiceAccount, Role | Kubernetes target. Roles are view, deploy, edit and are namespace scoped only |
| Team | Forgejo or GitHub team target |
| Role | OpenBao target |

![Binding validation](img/o-binding-validation.png)

| Button | Result |
|---|---|
| Add / Save | Validates and shows an error under each bad field (`Use lowercase letters, digits and dashes.`, `Select a repository.`, `Required.`). Otherwise saves, audit row, `Added <name>` or `Saved <name>` toast. The binding is Ready when the issuer is trusted on the target cluster. Otherwise it is Pending and the toast adds `Trust for this issuer is not applied on the cluster yet.` |
| Cancel | Closes |

![Edit a binding](img/o-flyout-binding-edit.png)

## Toasts

![Toast](img/o-toast.png)

A message at the bottom of the screen that disappears after about four seconds. Every button in the tables above that says
"toast" produces one.
