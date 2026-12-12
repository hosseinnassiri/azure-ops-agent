---
name: build-from-design
description: Build a workload from its approved design (workloads/<name>/design/design.yaml, merged on main) with `opsagent build <name>`, step 1 the landing zone request, step 2 main.bicep and the environment parameter files. Use in build runs and when a change to a designed workload must stay inside its design.
---

# Build a workload from its design

The design on main is signed off: build exactly what it lists, and do not edit it in a build
run. `bicep_validate` has a `design` step (`opsagent-design-check`): the design rules plus
**conformance**, which compares the build with the design. It must pass; read its
`conformance.deny` lines and fix the Bicep, not the design.

What conformance checks:
- The landing zone request has the design's environments, the same budget for each, and the
  same `app_roles` (as `appRoles`).
- Every design environment has `workloads/<name>/<env>.bicepparam`, and there are no others.
- Per environment, a `bicep snapshot` of `<env>.bicepparam` deploys exactly the component
  types the design lists for that environment (a component with `environments: [dev]` must
  not be in test or prd). Supporting resources do not count: diagnostic settings, alert
  rules, role assignments, locks, child resources.
- Where the snapshot shows a SKU name, it is the design's `sku.<env>`.
- A component with `auto_stop: true` has the tag `autoStop: 'true'` in dev (db-schedule
  stops it nights and weekends; the design priced it for about 290 hours).

## Step 1: landing zone (lz_vendor)

Follow the `vend-workload-lz` skill, with these values from design.yaml:
- `workloadName` = `workload`; `environments` = the design's, in order, each
  `{ name, budget }` with the design's budget (no `addressPrefix` unless a component needs a
  VNet, which the POC designs do not).
- `appRoles` = `app_roles` (an empty list stays `[]`).
- `deniedResourceTypes`: pilot's list, unchanged.
Only `workloads/<name>/landing-zone.bicepparam` changes in this step.

## Step 2: workload (bicep_author)

Write `workloads/<name>/main.bicep` and `<env>.bicepparam` for each design environment.
Copy the structure of `workloads/pilot/main.bicep`, which is held to its own design
(`workloads/pilot/design/`):
- Parameters `workloadName`, `environmentName` (`@allowed(['dev','test','prd','sandbox'])`),
  `runId`, `location`, `tags`; the `isSandbox`/`envKey`/`names` variables; the vended app
  identity `id-<name>-<env>` as `existing` (a sandbox run makes its own); `allTags` on
  every resource.
- One module per component: the design's `module` (`br/public:avm/...`, pinned to the exact
  latest version from `list_avm_metadata` or `opsagent-avm-versions`), the design's SKU per
  environment as a parameter whose value is set in each `<env>.bicepparam`.
- A component in fewer environments: a bool parameter (`databaseEnabled` in pilot), `true`
  by default and `false` in the parameter files of the other environments, and `if (...)`
  on its module and on anything that reads its outputs.
- `auth`: managed identity or Entra ID only (no keys, local auth off where the module
  allows); `public: false` keeps the default private access; `public: true` on a data
  service is allowed by exceptions.yaml only (the design policy checked that).
- `auto_stop: true`: add `autoStop: 'true'` to that module's tags in dev, e.g.
  `tags: union(allTags, environmentName == 'dev' ? { autoStop: 'true' } : {})`.
- `diagnostics: true`: `diagnosticSettings: [{ workspaceResourceId: <log>.outputs.resourceId }]`
  where the module has it (a Container Apps environment uses `appLogsConfiguration`).
- `alerts`: one `br/public:avm/res/insights/metric-alert` per entry, off in the sandbox,
  no action group (the agent polls fired alerts), as pilot's `apiErrors`. Because alerts are
  off in the sandbox, a wrong `metricName` only fails in dev: use the "Name in REST API"
  from Learn's "Supported metrics for <type>" page, never the portal display name. Known
  good: Container Apps `Requests` (dimension `statusCodeCategory`), `RestartCount`,
  `Replicas`, `CpuPercentage`, `MemoryPercentage`; PostgreSQL flexible `cpu_percent`,
  `memory_percent`, `storage_percent`, `is_db_alive`. Some types have no metric for a
  wished-for signal (Log Analytics daily cap use, Container Apps environment failures):
  leave the alert out and say so in the pull request; the design's `no_alerts_reason`
  covers that component.
- A Container App with no app code yet runs the placeholder image
  `mcr.microsoft.com/k8se/quickstart:latest` on port 80 (a parameter, so a later change
  sets the real image). Output `healthUrl` (`https://<fqdn>/`) for the post-deploy smoke
  test: the placeholder serves only `/`, so never `/health` or `/healthz` until the real
  image has that path. With Entra ID sign-in on the app, use `unauthenticatedClientAction:
  'Return401'`; the smoke test counts 401/403 as up.
- Once the app has a readiness endpoint that checks its dependencies as the app identity
  (pilot's `/readyz`), also output `readyUrl`: the post-deploy check then needs HTTP 200
  there, not just an answer. Leave it out for the placeholder image and for apps behind
  sign-in (their readiness path would answer 401).

Then `bicep format` each file, `get_deployment_snapshot` on each `<env>.bicepparam`,
`bicep_validate` on `workloads/<name>/main.bicep` (its design step must pass), and hand over
to the verifier.

## Update: a revised design for a built workload

A design pull request can change a workload that is already built. CI then calls the build
"pending" (the design changed after the last commit to the Bicep) and reports conformance
differences as warnings, so the design can merge first. `opsagent build <name>` sees the same
and runs an update: bring `landing-zone.bicepparam` and the Bicep in line with the revised
design in one pull request, which must pass conformance like any build. A new environment
needs its landing zone vended first (change only the landing zone request, then build again).

## Changes to a designed workload

A later `opsagent change` that adds, removes or resizes a component also updates
`design/design.yaml` in the same pull request (components, SKU, monthly_cost, pricing), so
conformance and the design rules still pass. The design files have CODEOWNERS review.
