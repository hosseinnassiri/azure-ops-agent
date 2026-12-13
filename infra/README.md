# Infrastructure

One Azure subscription (Visual Studio Professional, 50 a month of credit), with resource groups
standing in for landing zones. All Bicep uses Azure Verified Modules pinned to exact versions;
`scripts/check-bicep.sh` fails the build on any raw resource without an exception in
`policies/data/exceptions.yaml`.

## Deployments

| Template | Scope | Deployed by | Stack |
| --- | --- | --- | --- |
| `bootstrap/main.bicep` | subscription | you (Owner), once: `scripts/bootstrap-azure.sh` | none |
| `governance/main.bicep` | subscription | `deploy-governance` as `id-vend` | `stk-governance` |
| `agent-lz/main.bicep` | `rg-opsagent` | `deploy-agent-lz` as `id-deploy-opsagent` | `stk-opsagent` |
| `vending/main.bicep` + `workloads/<name>/landing-zone.bicepparam` | subscription | `deploy-vending` as `id-vend` (one approval) | `stk-lz-<name>` |
| `../workloads/pilot/main.bicep` | `rg-pilot-<env>` | `deploy-pilot` as `id-deploy-pilot-<env>` | `stk-pilot-<env>` |
| `../workloads/<name>/main.bicep` (vended workloads) | `rg-<name>-<env>` | `deploy-workloads` as `id-deploy-<name>-<env>` | `stk-<name>-<env>` |
| verification runs | `rg-sandbox` | the agent (`sp-opsagent-local`) | `stk-sbx-<runId>`, deleted when the run ends; `sandbox-cleanup` sweeps leftovers |

## Resource groups and identities

| Resource group | Holds | Who writes |
| --- | --- | --- |
| `rg-opsagent` | Key Vault, Service Bus `agent-triggers` queue, Foundry (AI Services) with model deployments, Log Analytics; the event routing to the queue (Event Grid system topic, alert Logic App, action group, alert processing rule) | `id-deploy-opsagent`; `id-vend` for event routing (governance) |
| `rg-opsagent-identity` | Deploy identities and their GitHub federated credentials | Owner, later `id-vend` |
| `rg-sandbox` | Per-run verification stacks | the agent; `id-deploy-opsagent` for cleanup |
| `rg-<workload>-<env>` (pilot: dev, test, prd) | the workload's stack, its app identity, VNet and cost guard policy (made by vending) | `id-deploy-<workload>-<env>`; `id-vend` for the landing zone |

| Identity | Rights | GitHub environment |
| --- | --- | --- |
| `id-vend` | Contributor, RBAC Administrator (condition: Reader, Contributor, AcrPull, Key Vault Secrets User, Key Vault Crypto User, Monitoring Metrics Publisher, Storage Blob Data Contributor, Azure Service Bus Data Sender, Azure Service Bus Data Receiver; service principals only), Resource Policy Contributor, all on the subscription | `vend` |
| `id-deploy-opsagent` | Contributor on `rg-opsagent` and `rg-sandbox`; constrained RBAC Administrator on `rg-sandbox` (cleanup deletes the sandbox's role assignments) | `opsagent`, `sandbox` |
| `id-deploy-<workload>-<env>` (made by vending) | Contributor on `rg-<workload>-<env>` | `<workload>-<env>` |
| `id-opsagent-events` | Azure Service Bus Data Sender on `rg-opsagent`: the Event Grid subscription and the alert Logic App put events on `agent-triggers` | none |
| `sp-opsagent-local` (agent, app registration with a certificate) | Reader on the subscription; Contributor and constrained RBAC Administrator on `rg-sandbox`; Key Vault Secrets User, Service Bus Data Receiver, Azure AI User and Cognitive Services OpenAI User on `rg-opsagent` | none (runs on your machine) |

The agent never deploys a workload. It opens PRs, and each environment's pipeline identity
deploys.

## Cost guardrails

No NAT Gateway, VNet or private endpoints: public endpoints with Entra ID auth only, recorded
as exceptions in `policies/data/exceptions.yaml`. Service Bus Basic, Log Analytics daily caps,
Container Apps scale to zero, one Burstable PostgreSQL server (pilot dev only), no Application Insights (not covered by the
credit). Budgets: subscription (50, alerts at 50/80/100%) and `rg-sandbox` (3). Foundry Global
Standard deployments are pay per token; token budgets per run are in `OPSAGENT_BUDGET_*`.
Each vended landing zone adds a budget per environment, all inside 40 a month together, and a
cost guard policy (`vending/README.md`).

## Azure Policy (`governance`)

Allowed locations and allowed resource-group locations (Canada Central), enforced. Required
tags on resource groups (`workload`, `environment`, `owner`, `costCenter`) in audit mode until
Azure-created groups are tagged, and tag inheritance from the resource group (modify effect).

## Agent event triggers (`governance/modules/events.bicep`)

Deployed by the governance stack because the subscription is their scope. Resource writes and
deletes in `rg-<workload>-<dev|test|prd>` (Event Grid system topic on the subscription,
deployments and stacks filtered out) and every fired alert outside `rg-sandbox` (alert
processing rule, action group `ag-opsagent`, Logic App `logic-opsagent-alerts`) go to the
`agent-triggers` queue, sent as `id-opsagent-events`. Order on first setup: re-run
`scripts/bootstrap-azure.sh` (identity, its Data Sender role, providers), then deploy
governance. `agentEvents=false` turns the routing off. Cost: Event Grid's first 100k
operations a month are free; the Logic App is pay per run.

## Known gaps

- Not yet deployed: templates build, lint and pass policy, but have not run what-if against
  the subscription.
- The post-deploy check is a zero-change what-if plus an HTTP smoke test. Alerts, Resource
  Health and automatic rollback come in M5.
- Approval for prd is a GitHub environment reviewer until the in-chat approval lands (M5).
- No Foundry project yet: the agent calls model deployments on the account endpoint. Add one
  when Foundry evaluations or agents are needed.
