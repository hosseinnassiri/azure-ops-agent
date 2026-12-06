# refapi: reference workload

A small but realistic app-team workload for the POC. The agent learns it (estate Q&A), watches
it for drift and policy gaps, and ships changes to it through dev, test and prod.

```
 rg-refapi-<env>  (stack stk-refapi-<env>)
 ┌────────────────────────────────────────────────────────────────────────┐
 │ cae-refapi-<env> ── ca-refapi-api (HTTPS, scales 0..N)                 │
 │                        │ identity id-refapi-<env> (made by vending)    │
 │   PostgreSQL psql-refapi-<env>-<suffix> / db app (Entra, dev only) ◄──┤
 │   Key Vault kv-refapi-<env>-<suffix>  (RBAC)                    ◄──────┤
 │   Log Analytics log-refapi-<env> (daily cap)                           │
 └────────────────────────────────────────────────────────────────────────┘
```

| Resource | Name | Notes |
| --- | --- | --- |
| Container Apps env + app | `cae-refapi-<env>`, `ca-refapi-api` | Consumption, scales to zero; placeholder image |
| PostgreSQL Flexible Server | `psql-refapi-<env>-<suffix>`, database `app` | Burstable B1ms, 32 GB, PostgreSQL 16, no HA or geo backup (~15-19 USD a month). Entra ID only, the app identity is admin. Dev only (`databaseEnabled = false` in test and prod) to stay inside the credit. Replaced Azure SQL, which the POC subscription can't create in Canada Central (ProvisioningDisabled). |
| Key Vault | `kv-refapi-<env>-<suffix>` | RBAC; the app identity has Secrets User (granted by vending) |
| Managed identity | `id-refapi-<env>` | Outside the stack, made by vending; no secrets anywhere |
| Log Analytics | `log-refapi-<env>` | 30-day retention, 0.05 GB/day cap |

Networking: public endpoints with Entra ID auth, no VNet or private endpoints, to stay inside
the 50 a month credit. Recorded as an exception in `policies/data/exceptions.yaml`.

Environments: **dev** and **test** deploy on merge once the previous stage's post-deploy
check passes; **prod** waits for one approval. Prod is a rehearsal stage on the Visual Studio
subscription, not a production workload. Region: Canada Central.

Why this shape: dependencies span identity, data and app services (good for `impact_of`), there
is real drift surface (scale, SKU, firewall rules), policies apply (tags, regions, public
access), and typical change requests are easy to state ("add Redis to refapi", "raise max
replicas", "add a storage account").

Sandbox mode: the agent's verifier deploys this template into `rg-sandbox` with
`environmentName = 'sandbox'` and `runId` (see `local/sandbox/bin/opsagent-params`). Names
then carry `sbx<4 chars of the run>`, the run creates its own app identity, and Key Vault
purge protection is off. dev, test and prod names do not change.

To replace it with a real app later, keep the folder shape and swap the contents.
