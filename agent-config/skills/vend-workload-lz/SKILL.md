---
name: vend-workload-lz
description: Vend a new workload landing zone (or change one) in the single-subscription POC by writing workloads/<name>/landing-zone.bicepparam for infra/vending. Use for requests like "create a landing zone for X", "onboard workload X", "give X a test environment" or "add a VNet to X".
---

# Vend a workload landing zone

A landing zone is one file, `workloads/<name>/landing-zone.bicepparam`. After the pull
request merges, `deploy-vending` (as id-vend, after one human approval) deploys it as the
subscription stack `stk-lz-<name>`. Per environment it makes `rg-<name>-<env>`, the app
identity `id-<name>-<env>`, the deploy identity `id-deploy-<name>-<env>` (GitHub OIDC,
Contributor on its group), the budget `budget-<name>-<env>`, the cost guard policy, and a
VNet `vnet-<name>-<env>` when the environment has an `addressPrefix`.

Limits live in `policies/data/config.yaml` under `vending` and are checked by
`policies/rego/opsagent/vending` (bicep_validate's landing-zone step shows the denies).

1. **Name.** 2 to 8 lower-case letters or digits, starting with a letter, not reserved
   (opsagent, sandbox, vend, platform, deploy). The folder is `workloads/<name>/`. Check no
   `workloads/<name>/landing-zone.bicepparam` exists and no resource group `rg-<name>-*` exists
   in Azure (unless the request changes that workload).
2. **Environments.** dev, test and prd unless the request names fewer. Never remove one
   from an existing landing zone.
3. **Budgets** (monthly, billing currency). Defaults: dev 3, test 2, prd 2. Each at most 25.
   Add up the budgets of every landing zone in `workloads/*/landing-zone.bicepparam` plus
   yours: the total must stay within 40. If it does not fit, stop and say so; do not shrink
   another workload's budget.
4. **Network.** Only if the request asks for networking (VNet, private endpoints, VNet
   integration). One /24 per environment from 10.100.0.0/16: list the `addressPrefix` values
   already used in every landing zone and take the lowest free ones (10.100.0.0/24,
   10.100.1.0/24, ...). The template carves a /25 `snet-apps` (Container Apps) and a /27
   `snet-pe` (private endpoints) out of each.
5. **App roles.** Default `['Key Vault Secrets User']`. Allowed: Key Vault Secrets User,
   Key Vault Crypto User, AcrPull, Monitoring Metrics Publisher, Storage Blob Data
   Contributor, Azure Service Bus Data Sender, Azure Service Bus Data Receiver. Anything else needs a human change (id-vend cannot grant it).
6. **Cost guard.** Copy `deniedResourceTypes` from `infra/templates/workload-reference/landing-zone.bicepparam`
   exactly; you may add types,
   never remove one.
7. Keep the `readEnvironmentVariable(...)` lines for location, owner, costCenter,
   budgetContactEmails, budgetStartDate and githubSubjectPrefix as the reference has them: the
   pipeline supplies those values. If the request names an owner, set `owner` to that value.
8. Run `bicep_validate` with the path `workloads/<name>/landing-zone.bicepparam`.
9. Hand over to the verifier (the orchestrator does this; if you are the orchestrator, do
   not skip it). It runs `bicep_validate`, then `whatif` and `sandbox_deploy` with template
   `infra/vending/main.bicep` and the landing-zone file as parameters: they deploy one
   environment's module (identity, roles, VNet) to rg-sandbox. `open_pull_request` is
   refused until that sandbox deploy passed. The subscription what-if is not available to
   the agent; deploy-vending posts it on the PR, so say that in the what-if summary.

Template (new workload `shop`, no VNet):

```bicep
using '../../infra/vending/main.bicep'

param workloadName = 'shop'
param environments = [
  { name: 'dev', budget: 3 }
  { name: 'test', budget: 2 }
  { name: 'prd', budget: 2 }
]
param appRoles = ['Key Vault Secrets User']
param deniedResourceTypes = [ /* the reference's list, unchanged */ ]
param location = readEnvironmentVariable('OPSAGENT_LOCATION', 'canadacentral')
param owner = readEnvironmentVariable('OPSAGENT_OWNER', 'TBD')
param costCenter = readEnvironmentVariable('OPSAGENT_COST_CENTER', 'poc')
param budgetContactEmails = split(readEnvironmentVariable('OPSAGENT_BUDGET_EMAILS', 'owner@example.com'), ',')
param budgetStartDate = readEnvironmentVariable('OPSAGENT_BUDGET_START', '2026-12-01')
param githubSubjectPrefix = readEnvironmentVariable('OPSAGENT_GITHUB_SUBJECT_PREFIX', 'repo:hosseinnassiri@18518616/azure-ops-agent@1478202621')
```

With a VNet in dev: `{ name: 'dev', budget: 3, addressPrefix: '10.100.0.0/24' }`.

After the landing zone exists, the workload's Bicep (`main.bicep` and `<env>.bicepparam` in
the same folder) is a separate request for bicep_author; `deploy-workloads` deploys it with
the vended identities. The workload template must use the vended app identity
(`existing` `id-<name>-<env>`) like `infra/templates/workload-reference/main.bicep` does, not create its own.
