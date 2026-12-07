# 4 - Runners

GitHub (ARC) and Forgejo runners in one place. Five tabs share a page header with a status strip.

Route prefix `#/runners`. Tabs: Runners, Pools, Job queue, Groups and scope, Registration.

## Runners tab

Route `#/runners`

![Runners](img/s-runners.png)

A status strip counts Online, Busy, Idle, Offline and Jobs queued. Below are filters (text, platform, status) and a table:
runner, platform, scope, labels, status (Busy, Idle, Offline, Draining) and the current job.

| Action | Result |
|---|---|
| New pool | Opens the [new-pool wizard](#new-runner-pool-wizard) |
| Drain | Needs ticked rows. Opens the [Drain dialog](7-dialogs-and-flyouts.md#drain-runners) |
| Restart | Needs ticked rows. An offline runner becomes Idle, its heartbeat resets. `Restarted n runners` toast |
| Remove | Needs ticked rows. Opens the [Remove runner dialog](7-dialogs-and-flyouts.md#remove-runners) |
| Runner name | Opens the runner |
| Refresh | `Refreshed` toast |

## Pools tab

Route `#/runners/pools`

![Pools](img/s-runners-pools.png)

One row per pool: name, platform, scope, labels, replicas (`3 of 6`, with `at max` when full), queue length and the pool's
actions. A solid chip marks a GitHub pool (an `AutoscalingRunnerSet`) and a dashed chip a Forgejo pool (a Deployment plus a
registration secret).

| Action | Result |
|---|---|
| New pool | Opens the wizard |
| Scale | Opens the [Scale panel](7-dialogs-and-flyouts.md#scale-a-pool) |
| Pause / Resume | Toggles the pool. `<pool> paused` or `<pool> resumed` toast |

## Job queue tab

Route `#/runners/queue`

![Job queue](img/s-runners-queue.png)

Jobs waiting for a runner: repo and workflow, platform, the `runs-on` labels, how long it has waited and a match result. The
match explains why the job is waiting and offers the fix that resolves it, so the queue doubles as a to-do list.

| Match | Button | Result |
|---|---|---|
| A pool matches but is at its maximum | Scale `<pool>` +2 | Raises the pool's maximum by 2 (capped at 20), starts a runner, starts the job and removes it from the queue. Audit row, `<pool> scaled up, job started` toast |
| No pool has the label | Create pool | Opens the wizard with the platform, scope and labels taken from the job |

| Action | Result |
|---|---|
| Export to CSV | `queue.csv exported` toast |
| Refresh | `Refreshed` toast |

## Groups and scope tab

Route `#/runners/groups`

![Groups and scope](img/s-runners-groups.png)

**GitHub runner groups.** A table of groups with repo access, whether public repos are allowed and how many pools use the
group. Selecting a group opens its editor below: Repository access (All repositories or Selected repositories with a
checkbox per repo) and Allow public repositories.

**Forgejo scope.** Forgejo has no runner groups. Access follows where the runner is registered (instance, org or repo) plus
labels. The table lists each Forgejo pool with its scope and a warning, for example `Instance-wide: every repo can use it`.

| Action | Result |
|---|---|
| Group name | Selects that group for editing |
| Save | Writes the group, audit row, `Saved group <name>` toast |
| Discard | Resets the editor to the saved group |

## Registration tab

Route `#/runners/registration`

![Registration](img/s-runners-registration.png)

**GitHub.** Shows that auth is through the GitHub App, so ARC mints short-lived registration tokens and no personal access
token is needed. If the App lacks the self-hosted runners (org) write permission the card says `Missing` and offers to fix it.

**Forgejo.** A table of registration tokens by scope (instance, org), shown masked with their last four characters, and
which pool uses each.

| Action | Result |
|---|---|
| Update App permissions | Opens the GitHub App page |
| Reset (on a token row) | Opens the [Reset token dialog](7-dialogs-and-flyouts.md#reset-a-registration-token) |

## One runner

Route `#/runner/<name>`

![Runner](img/s-runner-detail.png)

Essentials: status, scope, version, node, uptime, heartbeat and the current job. A health list checks that the runner is
registered, the pod is healthy and the runner version is up to date.

| Action | Result |
|---|---|
| Drain | Opens the [Drain dialog](7-dialogs-and-flyouts.md#drain-runners) |
| Restart | `Restarted 1 runner` toast |
| Remove | Opens the [Remove runner dialog](7-dialogs-and-flyouts.md#remove-runners). After confirming, returns to the Runners tab |
| Refresh | `Refreshed` toast |
| JSON view | Opens the JSON dialog |
| Open on GitHub (next to the current job) | Opens the run |

## New runner pool wizard

Routes `#/pools/new/1` to `#/pools/new/4`. Four steps with a progress bar: Basics, Labels and scaling, Identity, Review and
create. Each step validates before moving on. Previous goes back without losing what was entered. Cancel leaves the wizard.

### Step 1 - Basics

![Wizard step 1](img/s-newpool-1.png)

| Field | Notes |
|---|---|
| Platform | GitHub (ARC) or Forgejo. Changes the other fields |
| Pool name | Lowercase letters, digits and dashes. Rejected if a pool with that name exists |
| Scope | `org` or `repo` for GitHub. `instance`, `org` or `repo` for Forgejo |
| Organization (or Instance) | The org the pool registers in. The label becomes Instance when the Forgejo scope is instance |
| Runner group | GitHub only. Forgejo has no runner groups, so the field is hidden and a note says so |
| Runner image | A tagged runner image. Forgejo offers `code.forgejo.org/forgejo/runner` |
| Namespace | `arc-runners` or `forgejo-runners` |
| Ephemeral | One job per runner. GitHub only |
| Docker-in-Docker | Allows container builds in jobs |

![Wizard validation](img/o-wizard-validation.png)

### Step 2 - Labels and scaling

![Wizard step 2](img/s-newpool-2.png)

Labels are chips. Type a label and Add (letters, digits, dots, dashes, underscores only, at least one label required),
remove a chip with its x. Set min and max replicas. Max below min is rejected.

### Step 3 - Identity

![Wizard step 3](img/s-newpool-3.png)

Gives the pool and its jobs an identity without stored secrets. The pool's **runner pod identity** is a ServiceAccount and the
audience of its projected token. **Job identity** is explained but not set here: bindings are matched on token claims when a
job runs and are added afterwards under [Identity](5-identity.md).

### Step 4 - Review and create

![Wizard step 4](img/s-newpool-4.png)

A summary of platform, name, scope, labels, replicas, image and ServiceAccount. If something earlier is invalid a banner says
what and links back to that step.

| Action | Result |
|---|---|
| Create pool | Creates the pool and its minimum number of runners, audit row, `Pool <name> created. Applies on next reconcile.` toast, opens the Pools tab |
