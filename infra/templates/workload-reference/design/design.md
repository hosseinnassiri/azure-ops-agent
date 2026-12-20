# pilot: design

Back-filled on 2026-12-11 from `main.bicep` as it runs (M6 slice 2), so the pilot is held to
a design like every new workload. `design.yaml` is the machine-checked part:
`opsagent.design` checks the design, `opsagent.conformance` checks the Bicep against it.

## What it is

An internal HTTP API (`app/`, FastAPI) on Azure Container Apps with a PostgreSQL database and
a Key Vault, in dev, test and prd. prd is a rehearsal stage on the Visual Studio
subscription, not a production workload.

Reference: [Deploy microservices with Azure Container Apps](https://learn.microsoft.com/azure/architecture/example-scenario/serverless/microservices-with-container-apps),
reduced to one API, with no VNet, private endpoints or Front Door.

## Components and cost (a month)

| Component | Type | dev | test | prd |
| --- | --- | --- | --- | --- |
| log | Log Analytics (PerGB2018, 0.05 GB a day cap) | 0 | 0 | 0 |
| kv | Key Vault standard, RBAC | 0.1 | 0.1 | 0.1 |
| cae | Container Apps environment (Consumption) | 0 | 0 | 0 |
| api | Container App, 0.25 vCPU, 0 to 3 replicas (+1 metric alert, 0.55) | 0.55 | 0.55 | 0.55 |
| db | PostgreSQL Flexible Server B1ms, 32 GB, dev only, stopped nights and weekends (db-schedule) | 9.5 | | |
| **Total** | | **10.15** | **0.65** | **0.65** |
| **Budget** | | 20 | 3 | 3 |

## Well-Architected decisions

- **Reliability:** single region, no zone redundancy, no database HA, 7-day backups.
- **Security:** managed identity to Key Vault and PostgreSQL, Entra ID only, no secrets.
  Public endpoints by exception (`policies/data/exceptions.yaml`, review by 2027-03-31);
  the database firewall allows Azure services (0.0.0.0), with Entra ID only auth as the control.
- **Cost:** scale to zero, the database in dev only and stopped nights and weekends
  (tag `autoStop`, db-schedule; since 2026-12-13, it ran full time before), a daily log cap.
- **Operations:** Bicep with AVM, one Deployment Stack per environment, PRs with what-if
  and a post-deploy smoke test; the nightly scan reverts portal drift.
- **Performance:** HTTP autoscale from 0 to 3 replicas.

## Left out on purpose

- Private endpoints and a VNet (POC credit).
- A database in test and prd (40 a month envelope).
- Diagnostic settings on PostgreSQL (not wired yet; a candidate agent change).
