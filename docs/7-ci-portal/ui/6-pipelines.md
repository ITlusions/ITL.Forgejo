# 6 - Pipelines

Workflows, reusable workflows and actions across your repositories. It answers four questions: which pipelines does each
repo have, what do they call, which versions are in use, and where does each pipeline come from.

Route prefix `#/pipelines`. Tabs: Repositories, Central sources, Actions and versions, What to show. The command bar on
every tab has Scan repositories, Export to CSV and Refresh.

| Action | Result |
|---|---|
| Scan repositories | `Scan queued` toast. The real portal reads the workflow YAML of each repo |
| Export to CSV | `pipelines.csv exported` toast |
| Refresh | `Refreshed` toast |

## How a ref is judged

Every `uses:` has a ref. The portal classifies it and checks it against the latest version of its source.

| Status | Meaning |
|---|---|
| Current | A tag on the latest version (a major tag such as `v3` counts when the major matches) |
| Pinned | A commit SHA or an image digest that resolves to the latest version |
| Outdated | A tag, or a digest that resolves to a tag, behind the latest |
| Floating | A branch such as `@main`, which changes without notice |
| Unresolved | A digest that is in no tag listing, so its version is unknown |

**Digests.** A commit SHA or an image digest (`docker://image@sha256:...`) hides the version. The scanner resolves it to the
tag it points at, using the tag listing of the source repo or the registry manifest, and checks drift on that version. So
`5a1d9c0 = v7.1.0` is reported as outdated when `v7.2.0` exists. The tables show both: the short digest and the version it
resolves to, for example `5a1d9c0 -> v7.1.0`.

## Repositories tab

Route `#/pipelines`

![Repositories](img/s-pipelines.png)

Five tiles: repos with pipelines, workflows, central sources, floating refs and outdated refs. Below them a filter row
(text, platform, worst ref) and a table: repository, platform, workflows, callers, sources (the central repos it calls) and
the worst ref found in that repo.

| Action | Result |
|---|---|
| Repository name | Opens the [repo page](#one-repository) |
| Filters | Text, platform (GitHub, Forgejo) and worst ref (Floating, Outdated, Unresolved, Pinned, Current) |

## Central sources tab

Route `#/pipelines/central`

![Central sources](img/s-pipelines-central.png)

The inventory of repos that distribute reusable workflows and composite actions: repository, role, how many workflows and
actions it offers, its latest tag, how many repos consume it and an adoption bar (the share of uses already on the latest
version). A template-only repo is copied into new repos, not referenced, so it shows `not referenced`.

| Action | Result |
|---|---|
| Repository name | Opens the [central source page](#one-central-source) |

## Actions and versions tab

Route `#/pipelines/actions`

![Actions and versions](img/s-pipelines-actions.png)

One row per action or reusable workflow: name, type (Reusable workflow, Composite action, Third-party, Container image), the
versions in use with a count, the latest version, the worst status and how many repos use it. Filters: text and ref status.

## What to show tab

Route `#/pipelines/ideas`

![What to show](img/s-pipelines-ideas.png)

A catalogue of what this section can present. Each card has a title, why it is useful, the data it needs and where it would
live. Cards marked `In this design` are built here, the others are marked `Idea`:

| Built in the design | Idea |
|---|---|
| Pipeline structure per repo | Permissions and OIDC audience per workflow |
| Central repo inventory | Runner labels in use against the pools that exist |
| Version drift | Deprecated and archived actions |
| Digest to version | Update PRs that bump a ref across repos |
| Floating and unpinned refs | Duration and failure trends per reusable workflow |
| Where does a caller get its pipeline | Secrets and variables used (names only, never values) |
| Blast radius of a release | |

## One repository

Route `#/pipelines/repo/<name>`, tabs `.../workflows` and `.../versions`

Command bar: Open on GitHub (or Forgejo), Rescan, Refresh. A repo without workflows shows an empty state that points at the
starter templates.

### Structure tab

![Structure](img/s-pipeline-structure.png)

One diagram per workflow, in the same style as the package dependency diagram. A left box is the workflow file with its
triggers. An arrow labelled with the ref leads to the central reusable workflow it calls (solid blue box). Further arrows lead
to the actions that workflow uses (white boxes, dashed for third-party). Each box shows the source repo and the status. A
standalone workflow shows its own steps instead.

| Element | Meaning |
|---|---|
| Solid blue box | A central repo's workflow or action |
| Dashed box | A third-party action or container image |
| Arrow label | The ref in use. For a digest it shows the version it resolves to |
| Green label | Current or pinned |
| Orange label | Outdated, floating or unresolved |
| Chip next to the title | `Caller` (calls a reusable workflow) or `Standalone` |

### Workflows tab

![Workflows](img/s-pipeline-workflows.png)

Workflow file and name, kind (calls a reusable workflow, or standalone with its own steps), triggers and **source**: for a
caller, the repo, file and ref it points at, for a standalone workflow `defined here`. Plus the worst ref of that workflow.

### Sources and versions tab

![Sources and versions](img/s-pipeline-versions.png)

Every `uses:` in the repo: what is used, in which workflow, the ref, the **resolved version**, the latest version and the
status. A commit SHA is labelled `commit SHA` and an image digest `image digest`. A branch shows `moves with <branch>`, and
an unknown digest shows `not found`.

## One central source

Route `#/pipelines/source/<owner>~<repo>`, tabs `.../consumers` and `.../versions`. The slash in the repo name is written
`~` in the address.

Essentials: platform, latest tag, how many items it offers and how many repos consume it. Command bar: Open repository,
Refresh. JSON view opens the resource.

### Contents tab

![Contents](img/s-source-contents.png)

Each workflow and action the repo offers: name and description, type, path, latest version and how many times it is used.

### Consumers tab

![Consumers](img/s-source-consumers.png)

Every use of this repo: repository, workflow, what it uses, ref and status. This is the blast radius of a release. Before
tagging a new version, the rows on a floating or major tag are the repos that pick it up automatically.

### Versions tab

![Versions](img/s-source-versions.png)

The refs in use, grouped. A digest that resolves to a tag is counted with that tag. Columns: ref, kind (Tag, Branch,
Unresolved commit) and the repos using it. The latest tag is marked `Latest`. A line under the table lists every tag the repo
has.

## What the real portal needs

A scanner that reads the workflow YAML of each repo (`uses:`, `needs:`, `runs-on:`), the tag listing of each source repo for
the digest to version lookup, and registry manifests for container image digests.
