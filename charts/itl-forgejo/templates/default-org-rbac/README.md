# default-org-rbac

Yes — this folder sets the **default access-control tiers every Forgejo org gets**: an
admins/contributors/viewers team per org, each backed by a matching Keycloak group, kept in
sync on a schedule instead of wired by hand per org.

See `docs/4-org-rbac/4.1-overview.md` and `4.2-keycloak-governance.md` for the full picture
(why this exists, the Keycloak group-mapping model). This README stays narrow: what's
literally in this folder.

## Files

| File | What it is |
|---|---|
| `orgrbac-crd.yaml` | The `OrgRbac` CustomResourceDefinition - one CR per org (see schema below) |
| `orgrbac-instances.yaml` | Renders an `OrgRbac` CR for each entry in `values.yaml`'s `orgRbacInstances` |
| `orgrbac-reconciler-cronjob.yaml` | `CronJob` (`orgRbacController.schedule`, default every 5 min) that reconciles every `OrgRbac` CR - script: `scripts/default-org-rbac/reconcile_org_rbac.py` |
| `orgrbac-reconciler-access-rbac.yaml` | `ServiceAccount`/`Role`/`RoleBinding` for the reconciler above (two namespaces: this release's own, and the Keycloak admin-secret's) |

All four are gated on `orgRbacController.enabled` (`values.yaml`).

## What one reconcile pass does, per org

- Creates a Keycloak group per tier (`itl-<org-lower>-forgejo-<tier>` unless `keycloakGroup` is
  set explicitly - e.g. to reuse a pre-existing group name)
- Creates a Forgejo team per tier with `includes_all_repositories: true`, so every repo
  created in that org inherits the tier's access with zero per-repo action
- Ensures the "groups" group-membership protocol mapper exists on the shared `forgejo`
  Keycloak client (added once, reused by every org)
- Merges this org's tiers into Forgejo's **single, shared** OAuth2 group-team-map
  (`forgejo admin auth update-oauth --group-team-map`) - Forgejo has exactly one OAuth2 source
  for all orgs, so every `OrgRbac` CR's tiers get merged together, not applied independently

## Example

```yaml
# values.yaml
orgRbacInstances:
  - name: itlusions-rbac
    org: ITlusions
    tiers:
      - name: admins
        forgejoTeam: Owners
        permission: owner
        keycloakGroup: itl-forgejo-admins   # reuses a pre-existing group name
        members:
          - n.weistra@itlusions.nl           # full source of truth once set - see gotcha below
  - name: spotinfo-rbac
    org: SPOTinfo
    # no tiers: -> CRD default (admins/contributors/viewers, itl-spotinfo-forgejo-<tier> groups)
```

## Gotchas

- **`tiers[].members` is a full source of truth once set**, not an allow-list to add to
  elsewhere - removing a name on the next reconcile actually removes that person from the live
  Keycloak group. Omit the field entirely (not `[]`) to leave a tier's membership unmanaged.
- **`profile: advanced`** (default `simple`) additionally reconciles `scopedTeams` - per-repo
  teams for access that shouldn't follow the org-wide blanket tiers. It's additive: switching
  an org to `advanced` never removes its tiers.
- **`configureGithub`** is off by default - it reaches outside the cluster into a GitHub org
  this reconciler's token may not have admin rights on. Enable per-CR only where that's true.
- The CRD lives in `templates/`, not the chart's special `crds/` directory, deliberately - that
  directory is install-only (`helm upgrade` never updates it) and this schema is still evolving.
