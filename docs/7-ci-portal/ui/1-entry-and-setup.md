# 1 - Entry and setup

Pages a person sees before the portal shell, plus the one-time GitHub App setup.

## Landing

Route `#/`

![Landing](img/s-landing.png)

Public page. A headline, one paragraph, and the four steps of the flow: a repo is created, the webhook creates a CI
integration, the reconciler grants registry and cluster access, runners pick up jobs with OIDC identities.

| Action | Result |
|---|---|
| Sign in (top right) | Goes to the sign-in page |
| Set up | Starts the [GitHub App setup](#setup-step-1---learn) |
| Manage | Goes to the sign-in page, then the dashboard |

## Sign-in

Route `#/signin`

![Sign-in](img/s-signin.png)

Shows `Signing you in` and `Redirecting to Keycloak`. In the real portal this is the redirect to Keycloak. In the
prototype it continues to the dashboard on its own.

| Action | Result |
|---|---|
| Continue now | Skips the wait and opens the dashboard |
| Preview the not-authorized state | Opens the page below (prototype only) |

## Not authorized

Route `#/denied`

![Not authorized](img/s-denied.png)

Shown when the signed-in account is not on the manager list. It names the account and says to ask a manager to add you.

| Action | Result |
|---|---|
| Switch account | Back to sign-in |

## Setup wizard

Routes `#/setup/1`, `#/setup/2`, `#/setup/3`. A three-step progress bar (Learn, Create, Install) sits at the top. Finished
steps show a tick. Steps can be revisited with Previous.

### Setup step 1 - Learn

![Setup step 1](img/s-setup-1.png)

Explains what will be created (one GitHub App owned by the org, a webhook to this receiver, a `CIIntegration` per new
repo, optional runner pools and identity bindings) and which permissions the App requests (`metadata: read`,
`members: read`, `administration: write`).

| Action | Result |
|---|---|
| Next: Create | Step 2 |
| Cancel | Back to the landing page |

### Setup step 2 - Create

![Setup step 2](img/s-setup-2.png)

Shows the App manifest that will be sent to GitHub. Below it is a form for people who already have an App and want to
import it: App ID, Client ID, Client secret and Installation ID.

| Action | Result |
|---|---|
| Review and create on GitHub | Opens GitHub's manifest flow (prototype: a toast) |
| Import fields | Used when importing an existing App's credentials instead |
| Previous / Next: Install | Step 1 / step 3 |

### Setup step 3 - Install

![Setup step 3](img/s-setup-3.png)

Confirms the App exists and lists the orgs it may be installed on, each with a checkbox. An org that cannot be resolved is
listed with a hint to use the generic installation picker.

| Action | Result |
|---|---|
| Install on checked orgs | Marks the checked orgs as installed, marks the App configured, shows `Installed on checked orgs` and opens the overview |
| Go to resource | Opens the overview |
| Previous | Step 2 |
