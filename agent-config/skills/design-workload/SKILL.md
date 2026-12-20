---
name: design-workload
description: Design a new workload from a plain-language request (M6) as workloads/<name>/design/design.md and design.yaml, following the Cloud Adoption Framework and the Azure Well-Architected Framework, priced against the landing zone budgets. Use for requests like "design an architecture for X", "I need an app that does Y on Azure" or "propose a workload for Z", and to revise a design after review.
---

# Design a workload

A design is two files in `workloads/<name>/design/`:

- `design.md`, for the person who approves it: what is built, why, what it costs and what
  it trades away.
- `design.yaml`, for the policy (`policies/rego/opsagent/design`, run by `design_check`) and
  for the build that follows (`opsagent build <name>`: landing zone, then Bicep).

Merging the design PR is the sign-off. Nothing is deployed until then.

## Steps

1. **Name.** 2 to 8 lower-case letters or digits, starting with a letter, not reserved
   (opsagent, sandbox, vend, platform, deploy), not used by a folder in `workloads/` or a
   resource group `rg-<name>-*` (check with `resource_graph_query`). When revising a design,
   keep its name.
2. **Requirements.** Write down what the request says (users, data, availability, load,
   integrations) and, separately, what you assume. An assumption that changes the
   architecture goes in `open_questions` too. At most 5 questions in total.
3. **Reference architecture.** `learn_docs_search` the Azure Architecture Center for the
   closest match (for example "Architecture Center basic web application", "serverless
   event processing", "Container Apps microservices"), then `learn_docs_fetch` it. Start from
   it and list every departure with its reason (most are cost: the POC has about 50 a
   month for everything).
4. **Components.** One entry per Azure resource the workload owns (not the landing zone's
   resource groups, identities, budgets or policy). For each: the resource type, the AVM
   module (`list_avm_metadata` to confirm the name; `br/public:avm/res/...` without the
   version, the build pins it), the SKU per environment, auth, whether it is public, the
   alerts, and what it depends on. The landing zone already gives each environment an app
   identity `id-<name>-<env>`; use it (managed identity) rather than adding identities.
   Log Analytics is a component of the workload (one small workspace per environment with a
   daily cap), like in `infra/templates/workload-reference`.
5. **WAF review.** `waf_service_guide` for every service. Record at least one decision per
   pillar with its trade-off, and the recommendations you did not follow and why.
6. **CAF alignment.** Landing zone placement (one resource group per environment,
   `rg-<name>-<env>`, vended by `infra/vending`), naming (`<abbreviation>-<name>-<env>`, CAF
   abbreviations such as `ca-`, `cae-`, `kv-`, `psql-`, `st-`, `log-`), required tags
   (workload, environment, owner, costCenter, managedBy), region canadacentral, governance
   (Azure Policy at subscription scope, cost guard, budgets).
7. **Cost.** `azure_retail_prices` per component and environment (region canadacentral,
   the exact SKU, USD) and record what it returned under `pricing`: an hourly price is
   x 730 a month (a B1ms database at 0.0185 an hour is 13.5, not 0.5). Under the 40
   envelope (a new workload gets at most what the other landing zones leave) PostgreSQL runs in dev only
   (`environments: [dev]`), with `auto_stop: true` and `hours: 290`: db-schedule stops it
   nights and weekends (decided 2026-12-10). test and prd have no database; say what the
   app does there (for example in-memory or read-only) and list it under not_followed. Consumption tiers that scale to zero cost
   what is left after the free grant: `pricing.<env>.usage` is the billed units a month after
   the grant (0 when it stays inside it) and design_check checks monthly_cost >= unit_price
   x usage; write the usage behind it in design.md (requests, vCPU-seconds, GB a day). Every
   metric alert costs about 0.55 a month (measured on a live workload, 2026-12-19): a component's monthly_cost
   is its price plus 0.55 per entry in `alerts`, and design_check denies less. Keep alerts
   few. Price
   every component in one `azure_retail_prices` call (a list of queries). Budgets: dev 3, test 2, prd 2 by
   default, raised only as far as the estimate needs plus about 30% headroom, each at most 25,
   and every landing zone together within 40 (read `workloads/*/landing-zone.bicepparam`).
   A component may run in fewer environments (`environments: [dev]`), as the database in
   `infra/templates/workload-reference` does, to fit the budget.
8. **Write both files, run `design_check`, fix every deny.** Re-run after each edit.

## design.yaml

```yaml
schema_version: 1
workload: shop                     # = the folder name
title: Order API for the web shop
request: >-                        # the user's words, and the answers they gave
  An API for web shop orders with a small database, Entra ID sign-in.
location: canadacentral
reference_architecture:
  name: Basic web application
  url: https://learn.microsoft.com/azure/architecture/web-apps/app-service/architectures/basic-web-app
  departures:
    - Container Apps instead of App Service (scale to zero; App Service plans are denied in the sandbox)
requirements:
  users: Shop staff, about 20, Entra ID sign-in
  availability_target: 99.5        # percent, for prd
  rto_hours: 24
  rpo_hours: 24
  data_classification: internal    # public | internal | confidential
  load: under 10 requests per second
assumptions:
  - No traffic outside business hours, so scale to zero is acceptable
environments:                      # each becomes rg-shop-<env> with this monthly budget
  - {name: dev, budget: 12}        # all landing zones together stay within 40
  - {name: test, budget: 2}
  - {name: prd, budget: 4}
app_roles: []                      # roles the app identity gets (vending list only)
components:
  - name: log
    type: microsoft.operationalinsights/workspaces
    module: br/public:avm/res/operational-insights/workspace
    purpose: Logs and metrics for every component
    sku: {dev: PerGB2018, test: PerGB2018, prd: PerGB2018}
    auth: entra
    public: false
    diagnostics: true
    no_alerts_reason: Daily cap; ingestion is watched by the subscription budget
    monthly_cost: {dev: 0, test: 0, prd: 0.5}
    pricing:                       # the retail price behind each monthly_cost
      dev: {unit_price: 2.99, unit: consumption, usage: 0}      # per GB; within the free 5 GB
      test: {unit_price: 2.99, unit: consumption, usage: 0}
      prd: {unit_price: 2.99, unit: consumption, usage: 0.15}  # GB billed after the free 5 GB
  - name: api
    type: microsoft.app/containerapps
    module: br/public:avm/res/app/container-app
    purpose: The order API
    sku: {dev: "consumption 0.25 vCPU, 0-1 replicas", test: "consumption 0.25 vCPU, 0-1 replicas", prd: "consumption 0.5 vCPU, 1-3 replicas"}
    auth: entra                    # entra | managed-identity | none (no keys)
    public: true                   # HTTPS ingress
    diagnostics: true
    alerts: ["HTTP 5xx above 5 in 5 minutes", "replica restarts above 3 in 15 minutes"]
    depends_on: [log, db]
    monthly_cost: {dev: 1.1, test: 1.1, prd: 2.6}   # price x usage + 2 alerts x 0.55
    pricing:
      dev: {unit_price: 0.000024, unit: consumption, usage: 0}      # vCPU-seconds billed after the free 180,000
      test: {unit_price: 0.000024, unit: consumption, usage: 0}
      prd: {unit_price: 0.000024, unit: consumption, usage: 60000}  # 0.5 vCPU, 1 replica warm in business hours
  - name: db
    type: microsoft.dbforpostgresql/flexibleservers
    module: br/public:avm/res/db-for-postgre-sql/flexible-server
    environments: [dev]            # optional: fewer environments than the design
    auto_stop: true                # stopped nights and weekends by db-schedule (tag autoStop)
    sku: {dev: Standard_B1ms}
    auth: entra
    public: true                   # only where exceptions.yaml allows it
    diagnostics: true
    alerts: ["CPU above 80% for 15 minutes"]
    monthly_cost: {dev: 9.5}       # 0.0185 an hour x 290 hours = 5.4, plus 32 GB storage 4.1
    pricing:
      dev: {unit_price: 0.0185, unit: hour, hours: 290}   # policy: monthly_cost >= unit_price x hours
waf:                               # every pillar needs at least one entry
  reliability:
    - decision: Single region, no zone redundancy
      tradeoff: Lower availability (99.5) for a fraction of the cost
  security:
    - decision: Entra ID auth only, managed identity to Key Vault and the database
      tradeoff: None for the app; operators need Entra accounts
  cost_optimization:
    - decision: Scale to zero in dev and test
      tradeoff: Cold start of a few seconds on the first request
  operational_excellence:
    - decision: Everything in Bicep with AVM, deployed as Deployment Stacks through PRs
      tradeoff: Portal changes are drift and get reverted
  performance_efficiency:
    - decision: HTTP autoscale rule, 1 to 3 replicas in prd
      tradeoff: Burst above 3 replicas queues
not_followed:                      # WAF recommendations left out on purpose
  - recommendation: A database in test and prd, zone-redundant in prd
    reason: POC envelope of 40 a month; PostgreSQL in dev only, stopped at night
  - recommendation: Private endpoints for Key Vault and PostgreSQL
    reason: POC credit; public endpoints with Entra ID auth by exception (exceptions.yaml)
open_questions:                    # shown as warnings on the PR
  - Is 99.5% availability enough for prd?
```

`design_check` denies: a bad or reserved name, a file outside `workloads/<name>/design/`, a
region not allowed, a reference that is not on learn.microsoft.com, a missing WAF pillar,
budgets over the limits (also across all landing zones), an estimate over an environment's
budget, a missing SKU, cost or `pricing` for an environment, a `monthly_cost` below its
retail price (`consumption`: unit_price x `usage`, the billed units a month after the free grant;
`hour`: unit_price x 730, or x `hours` when it runs fewer; `month`: unit_price x
`quantity`; `consumption` is not recomputed), a resource type the cost guard denies, a
module that is not AVM (unless `exceptions.yaml` allows that raw type), keys auth, a data
service without Entra or managed identity, a public data service without an exception for
`rg-<name>-<env>`, a component without diagnostics (or `no_diagnostics_reason`) or without an
alert (or `no_alerts_reason`), an unknown dependency or app role.

## design.md

Headings, in this order (short; tables over prose):

1. **Summary**: what it is, for whom, in three sentences, and the monthly cost.
2. **Requirements and assumptions**: two lists.
3. **Reference architecture**: link, and each departure with its reason.
4. **Architecture**: a Mermaid `flowchart LR` of the components inside `rg-<name>-<env>`,
   with users, Entra ID and Log Analytics; then a numbered workflow, one line per arrow.
5. **Components**: table of name, Azure service, SKU per environment, auth, public or not.
6. **Landing zone (CAF)**: environments, resource groups, budgets, app identity and roles,
   naming, tags, region, policies that apply.
7. **Well-Architected review**: one table per pillar (decision, trade-off), then the
   recommendations not followed and why.
8. **Cost**: table per environment and component (retail prices, region, date), total
   against budget, and what changes the cost most.
9. **Operations**: alerts, diagnostics, how the nightly drift scan and alert triage cover it.
10. **Open questions**.
