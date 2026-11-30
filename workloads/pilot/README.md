# Pilot: refapi reference workload

A small but realistic app-team workload for the POC. The agent learns it (estate Q&A), watches
it for drift and policy gaps in dev and test, and ships changes to it in dev.

```
             spoke VNet (per environment, optional peering to the platform hub)
 ┌───────────────────────────────────────────────────────────────────────────────┐
 │ snet-aca        internal Container Apps env ── ca-refapi-api (HTTP, 1..N)      │
 │                                 │ managed identity id-refapi-<env>             │
 │ snet-postgres   PostgreSQL Flexible 16 (VNet-integrated, Entra auth only) ◄────┤
 │ snet-pe         Key Vault private endpoint (RBAC, no public access)      ◄─────┤
 └───────────────────────────────────────────────────────────────────────────────┘
  Log Analytics: app logs and diagnostics. Private DNS: vault, postgres, ACA domain.
```

| Resource | Name | Notes |
| --- | --- | --- |
| Resource group | `rg-refapi-<env>` | One Deployment Stack per environment: `stk-refapi-<env>` |
| VNet | `vnet-refapi-<env>` | /23: ACA /24, private endpoints /27, Postgres /28 |
| Container Apps env + app | `cae-refapi-<env>`, `ca-refapi-api` | Internal ingress only; placeholder image until the app team ships one |
| PostgreSQL Flexible | `psql-refapi-<env>-<suffix>` | Entra auth only, database `app`; the app identity is admin for the POC |
| Key Vault | `kv-refapi-<env>-<suffix>` | RBAC; the app identity has Secrets User |
| Managed identity | `id-refapi-<env>` | No secrets anywhere: the app gets tokens for Postgres and Key Vault |
| Log Analytics | `log-refapi-<env>` | 30-day retention |

Environments: **dev** (deployed by `deploy-pilot` on merge, the only environment the agent
changes in the POC) and **test** (deployed by hand for now, read-only for the agent, used for
drift checks). Region: Canada Central.

Why this shape: it exercises the things the POC must prove. Dependencies span network,
identity, DNS and data services (good for `impact_of`), there is real drift surface (scale,
SKU, network rules), policies apply (tags, private only), and typical change requests are
easy to state ("add Redis to dev", "raise max replicas", "add a storage account with a
private endpoint").

To replace it with a real app later, keep the folder shape (`main.bicep` plus one
`.bicepparam` per environment) and swap the contents.
