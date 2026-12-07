# pilot: reference workload

A small but realistic app-team workload for the POC. The agent learns it (estate Q&A), watches
it for drift and policy gaps, and ships changes to it through dev, test and prd.

```
 rg-pilot-<env>  (stack stk-pilot-<env>)
 ┌────────────────────────────────────────────────────────────────────────┐
 │ cae-pilot-<env> ── ca-pilot-api (HTTPS, scales 0..N)                 │
 │                        │ identity id-pilot-<env> (made by vending)    │
 │   PostgreSQL psql-pilot-<env>-<suffix> / db app (Entra, dev only) ◄──┤
 │   Key Vault kv-pilot-<env>-<suffix>  (RBAC)                    ◄──────┤
 │   Log Analytics log-pilot-<env> (daily cap)                           │
 └────────────────────────────────────────────────────────────────────────┘
```

| Resource | Name | Notes |
| --- | --- | --- |
| Container Apps env + app | `cae-pilot-<env>`, `ca-pilot-api` | Consumption, scales to zero; runs the pilot API from `app/` (port 8080) |
| PostgreSQL Flexible Server | `psql-pilot-<env>-<suffix>`, database `app` | Burstable B1ms, 32 GB, PostgreSQL 16, no HA or geo backup (~15-19 USD a month). Entra ID only, the app identity is admin. Dev only (`databaseEnabled = false` in test and prd) to stay inside the credit. Replaced Azure SQL, which the POC subscription can't create in Canada Central (ProvisioningDisabled). |
| Key Vault | `kv-pilot-<env>-<suffix>` | RBAC; the app identity has Secrets User (granted by vending) |
| Managed identity | `id-pilot-<env>` | Outside the stack, made by vending; no secrets anywhere |
| Log Analytics | `log-pilot-<env>` | 30-day retention, 0.05 GB/day cap |

Networking: public endpoints with Entra ID auth, no VNet or private endpoints, to stay inside
the 50 a month credit. Recorded as an exception in `policies/data/exceptions.yaml`.

Environments: **dev** and **test** deploy on merge once the previous stage's post-deploy
check passes; **prd** waits for one approval. The prd stage is a rehearsal stage on the Visual Studio
subscription, not a production workload. Region: Canada Central.

Why this shape: dependencies span identity, data and app services (good for `impact_of`), there
is real drift surface (scale, SKU, firewall rules), policies apply (tags, regions, public
access), and typical change requests are easy to state ("add Redis to pilot", "raise max
replicas", "add a storage account").

Sandbox mode: the agent's verifier deploys this template into `rg-sandbox` with
`environmentName = 'sandbox'` and `runId` (see `local/sandbox/bin/opsagent-params`). Names
then carry `sbx<4 chars of the run>`, the run creates its own app identity, and Key Vault
purge protection is off. dev, test and prd names do not change.

## The app (`app/`)

A small FastAPI service, image `ghcr.io/hosseinnassiri/pilot-api:<app/VERSION>`:

| Path | What it answers |
| --- | --- |
| `/healthz` | Liveness: `{"status": "ok"}` when the process serves. No dependency calls. Used by the Container Apps liveness and readiness probes and the post-deploy smoke test (output `healthUrl`). |
| `/readyz` | Dependencies, reached as the app identity: Key Vault (lists secret metadata) and PostgreSQL (Entra token login, `select version()`). 200 when all configured ones answer, 503 with the failing check and its reason otherwise. A dependency that isn't configured (no database in test and prd) is `skipped`. |
| `/version` | App version, environment and Container Apps revision. |

Run it locally: `cd workloads/pilot/app && uv run pytest && uv run uvicorn pilot_api.main:app --app-dir src --port 8080`.

Shipping a new version: change the code and bump `app/VERSION` in the same PR (deploy-pilot fails
the PR otherwise). After merge deploy-pilot builds and pushes the new tag, then dev, test and prd
pick it up through `main.bicep`'s `apiImage` default, which reads the same file. The package
must be public on GHCR (Container Apps pulls it without credentials, no registry cost).

To replace it with a team's real app later, keep the folder shape and swap the contents.
