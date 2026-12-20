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
- Every environment has a health model (`Microsoft.CloudHealth/healthmodels`, M7), unless its
  parameter file sets `healthModelEnabled = false` (a warning), with at most
  `health_model_max_metric_signals` (4) metric signals and no log signals.
- A component with `auto_stop: true` has the tag `autoStop: 'true'` in dev (db-schedule
  stops it nights and weekends; the design priced it for about 290 hours).

## Step 1: landing zone (lz_vendor)

Follow the `vend-workload-lz` skill, with these values from design.yaml:
- `workloadName` = `workload`; `environments` = the design's, in order, each
  `{ name, budget }` with the design's budget (no `addressPrefix` unless a component needs a
  VNet, which the POC designs do not).
- `appRoles` = `app_roles` (an empty list stays `[]`).
- `deniedResourceTypes`: the list in `infra/templates/workload-reference/landing-zone.bicepparam`, unchanged.
Only `workloads/<name>/landing-zone.bicepparam` changes in this step.

## Step 2: workload (bicep_author)

Write `workloads/<name>/main.bicep` and `<env>.bicepparam` for each design environment.
Copy the structure of `infra/templates/workload-reference/main.bicep` (the reference template: an API with a
Key Vault and a dev-only database, held to its own design in `infra/templates/workload-reference/design/`; nothing
deploys it):
- Parameters `workloadName`, `environmentName` (`@allowed(['dev','test','prd','sandbox'])`),
  `runId`, `location`, `tags`; the `isSandbox`/`envKey`/`names` variables; the vended app
  identity `id-<name>-<env>` as `existing` (a sandbox run makes its own); `allTags` on
  every resource.
- One module per component: the design's `module` (`br/public:avm/...`, pinned to the exact
  latest version from `list_avm_metadata` or `opsagent-avm-versions`), the design's SKU per
  environment as a parameter whose value is set in each `<env>.bicepparam`.
- A component in fewer environments: a bool parameter (`databaseEnabled` in the reference), `true`
  by default and `false` in the parameter files of the other environments, and `if (...)`
  on its module and on anything that reads its outputs.
- `auth`: managed identity or Entra ID only (no keys, local auth off where the module
  allows); `public: false` keeps the default private access; `public: true` on a data
  service is allowed by exceptions.yaml only (the design policy checked that).
- `auto_stop: true`: add `autoStop: 'true'` to that module's tags in dev, e.g.
  `tags: union(allTags, environmentName == 'dev' ? { autoStop: 'true' } : {})`.
- `diagnostics: true`: `diagnosticSettings: [{ workspaceResourceId: <log>.outputs.resourceId }]`
  where the module has it. A Container Apps environment uses
  `appLogsConfiguration: { destination: 'azure-monitor' }` plus a diagnostic setting with
  `logAnalyticsDestinationType: 'Dedicated'` and the ContainerAppConsoleLogs and
  ContainerAppSystemLogs categories, as in the reference. Never `destination: 'log-analytics'`: AVM
  workspaces turn local auth off, so that feed is silently dropped.
- `alerts`: one `br/public:avm/res/insights/metric-alert` per entry, off in the sandbox,
  no action group (the agent polls fired alerts): `scopes: [<module>.outputs.resourceId]`,
  `targetResourceType`, `targetResourceRegion: location`, `windowSize: 'PT5M'`, and
  `criteria` of `odata.type` `Microsoft.Azure.Monitor.SingleResourceMultipleMetricCriteria`
  with one `StaticThresholdCriterion`. Because alerts are
  off in the sandbox, a wrong `metricName` only fails in dev: use the "Name in REST API"
  from Learn's "Supported metrics for <type>" page, never the portal display name. Known
  good: Container Apps `Requests` (dimension `statusCodeCategory`), `RestartCount`,
  `Replicas`, `CpuPercentage`, `MemoryPercentage`; PostgreSQL flexible `cpu_percent`,
  `memory_percent`, `storage_percent`, `is_db_alive`; Service Bus namespace
  `ActiveMessages`, `DeadletteredMessages` (dimension `EntityName`), `ServerErrors`,
  `ThrottledRequests`. Some types have no metric for a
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
  (the reference's `/readyz`), also output `readyUrl`: the post-deploy check then needs HTTP 200
  there, not just an answer. Leave it out for the placeholder image and for apps behind
  sign-in (their readiness path would answer 401).
- A queue (Service Bus Basic, `br/public:avm/res/service-bus/namespace`): copy
  `infra/agent-lz/main.bicep`'s `sb` module (`skuObject: { name: 'Basic' }`,
  `disableLocalAuth: true`, `publicNetworkAccess: 'Enabled'` by exception, queues with
  `maxDeliveryCount`, `deadLetteringOnMessageExpiration: true`). Basic has queues only (no
  topics). Apps reach it as the app identity, which the landing zone gives Azure Service Bus
  Data Sender/Receiver (`app_roles`); pass the namespace as an env variable
  (`SERVICEBUS_NAMESPACE` = `<name>.servicebus.windows.net`), never a connection string.
- A queue worker is a Container App with no ingress (`disableIngress: true`), `minReplicas`
  0, and a KEDA scale rule that reads the queue as the app identity (no secret):
  `rules: [{ name: 'queue', custom: { type: 'azure-servicebus', metadata: { namespace:
  <namespace name>, queueName: <queue>, messageCount: '5' }, identity: <app identity
  resource id> } }]` (the sandbox uses the run's own identity). The worker has no
  `healthUrl`; the smoke test checks the API only.

- **Health model (M7).** Every workload gets `infra/modules/health-model.bicep` as module
  `healthModel`, copied from the reference's "Health model" section: parameters `healthModelEnabled`
  and `healthModelInSandbox` (both `true` by default) (keep it in the sandbox: a workload that turned it off
  there found a bad entity name only in dev), names `hm: 'hm-<name>-<envKey>'` and
  `healthId: 'id-<name>-<envKey>-health'`, the vended health identity as `existing` (a
  sandbox run creates its own and gives it Reader, as the reference does), `unhealthyAlertSeverity`
  `Sev1` (none in the sandbox), `degradedAlertSeverity` `Sev3` in test and prd only, and the
  output `healthModelName`. Entities, from design.yaml:
  - One entity per component, `name` = the component's name (at least 3 characters: the
    API rejects `sb`, so use e.g. `servicebus`), `resourceId` built with
    `resourceId('<type>', names.<x>)` from names, never a module output (the conformance
    check counts signals on `bicep snapshot`).
  - Parent: the component that serves users (usually the API) has no parent (the root);
    every other component's parent is that entity. A component the app keeps working
    without (a log workspace, a cache, a database stopped at night by `auto_stop`) gets
    `impact: 'Limited'`.
  - Skip a component that has neither Resource Health nor a metric signal: Container Apps
    environments and Container Apps have no Resource Health (422), so an environment
    entity stays Unknown forever. A Container App entity is still added, for its metrics.
  - Metric signals: the component's `alerts`, as the same metric, aggregation and threshold
    as its alert rule (`unhealthy`: the alert threshold; `degraded`: `GreaterThan 0` for
    error counts), `timeGrain`/`refreshInterval` default `PT5M`. At most 4 in total per
    environment; when the design lists more alerts, keep the ones on the user-facing
    component first and say in the pull request which you left out.
  The model costs 0.30 USD a month per metric signal and nothing for Resource Health; it is
  a supporting resource, so the design does not list it. `infra/templates/workload-reference/main.bicep` is
  a built example.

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
