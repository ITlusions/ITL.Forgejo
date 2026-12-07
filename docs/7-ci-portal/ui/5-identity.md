# 5 - Identity

Federated credentials: who may assume what, matched on OIDC token claims instead of stored secrets. Three tabs share one
header: Bindings, Cluster trust, Access matrix.

A **binding** says: a token from this issuer, with this subject and audience, is exchanged for access to this target. Two
modes exist:

| Mode | Token | Subject looks like |
|---|---|---|
| Job | The workflow's OIDC token | `repo:ITlusions/ITL.Portal.Web:environment:prod` |
| Pod | The runner pod's projected ServiceAccount token | `system:serviceaccount:arc-runners:itl-linux-x64` |

A target is a Kubernetes ServiceAccount and role in a cluster, a Forgejo or GitHub team, or an OpenBao role.

## Bindings tab

Route `#/identity`

![Bindings](img/s-identity.png)

Columns: name, mode, audience, subject, target and state. State is Ready, Pending (the issuer's trust is not applied on the
target cluster yet) or Wildcard (the subject contains `*`, shown with a warning). Filters: text (name, subject or audience)
and mode (Job, Pod).

| Action | Result |
|---|---|
| Add binding | Opens the [Add a binding panel](7-dialogs-and-flyouts.md#add-or-edit-a-binding) |
| Revoke (n) | Greyed out unless exactly one row is ticked. Opens the [Revoke dialog](7-dialogs-and-flyouts.md#revoke-a-binding) |
| Binding name | Opens the binding |
| Refresh | `Refreshed` toast |

## Cluster trust tab

Route `#/identity/trust`

![Cluster trust](img/s-identity-trust.png)

Pick a cluster. The table lists each issuer trusted by that cluster's API server with its audiences, how many bindings use it
and its state (Active or Not applied). Below it is the claim mapping the API server uses (the username built from the
repository and environment, and the validation rules such as `runner_environment == "self-hosted"` and
`repository_owner == "ITlusions"`). A note warns that applying changes the API server configuration.

| Action | Result |
|---|---|
| Cluster dropdown | Switches the cluster shown |
| Apply to cluster | Greyed out when every issuer is already Active. Opens the [Apply trust dialog](7-dialogs-and-flyouts.md#apply-trust-to-a-cluster) |
| Preview config | Opens the generated `AuthenticationConfiguration` in a [dialog](7-dialogs-and-flyouts.md#preview-authentication-config) |
| Refresh | `Refreshed` toast |

## Access matrix tab

Route `#/identity/matrix`

![Access matrix](img/s-identity-matrix.png)

A grid of who can reach what. Rows are repos (and runner pods), columns are targets (for example K8s prod / portal, Forgejo /
ci-publishers, OpenBao / runner-base). A cell shows the role granted, or `-` for no access. A wildcard grant shows with a
warning icon.

| Action | Result |
|---|---|
| Select a cell | Opens the binding that grants it |
| Refresh | `Refreshed` toast |

## One binding

Route `#/identity/b/<name>`, tabs `.../test` and `.../activity`

Command bar: Edit, Revoke, Refresh.

| Action | Result |
|---|---|
| Edit | Opens the [binding panel](7-dialogs-and-flyouts.md#add-or-edit-a-binding) filled with this binding |
| Revoke | Opens the [Revoke dialog](7-dialogs-and-flyouts.md#revoke-a-binding). After confirming, returns to the list |
| Refresh | `Refreshed` toast |

### Properties tab

![Binding properties](img/s-binding-properties.png)

Read-only: mode, issuer, subject, audience, self-hosted only (yes or no), fork pull requests (blocked or allowed), target and
state.

### Test and use tab

![Test and use](img/s-binding-test.png)

A token simulator. It answers the question that otherwise needs a failed deploy: would this token be accepted?

| Part | Content |
|---|---|
| Sample token | Editable claims: issuer (GitHub Actions, Forgejo Actions, Kubernetes), audience, subject, `runner_environment` (self-hosted or github-hosted) and a checkbox `Request comes from a fork pull request` |
| Result | One row per claim with pass or fail. `iss` is trusted, unknown, or (for a Kubernetes target) not trusted or not yet applied on the cluster. `aud` must equal the binding's audience. `sub` is matched against the binding's subject, wildcards included. `runner_environment` is checked only when the binding requires self-hosted runners. `event_name` is checked only for job bindings and fails for a fork pull request unless forks are allowed |
| Banner | Green `Accepted` with the target the token would be exchanged for, or red `Rejected` with every failing claim |
| Workflow snippet | A copyable workflow step that requests a token with this binding's audience and, for a Kubernetes target, calls `kubectl` with it |

The sample starts from the binding's own values, except that the production deploy binding starts as `github-hosted` so the
rejected state is visible first.

| Action | Result |
|---|---|
| Change a claim | The result updates immediately |
| Copy | Copies the snippet, `Copied to clipboard` toast |

### Activity tab

![Binding activity](img/s-binding-activity.png)

When the binding was last used and by which run: time, result (succeeded) and detail (`Token exchanged`).
