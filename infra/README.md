# Infrastructure

All Bicep uses Azure Verified Modules pinned to exact versions. `scripts/check-bicep.sh`
fails the build on any raw resource without an exception in `policies/data/exceptions.yaml`.

## Deployments

| Template | Scope | Deployed by | Stack |
| --- | --- | --- | --- |
| `bootstrap/identities.bicep` | agent LZ subscription | a human, once (`scripts/bootstrap-azure.sh`) | none |
| `bootstrap/role-assignments.bicep` | each target subscription | a human, once | none |
| `agent-lz/main.bicep` | agent LZ subscription | `deploy-agent-lz` as `id-deploy-opsagent` | `stk-opsagent-poc` |
| `sandbox/main.bicep` | sandbox subscription | `deploy-agent-lz` as `id-deploy-opsagent` | `stk-opsagent-sandbox` |
| `../workloads/pilot/main.bicep` | pilot dev subscription | `deploy-pilot` as `id-deploy-dev` | `stk-refapi-dev` |

## Agent landing zone (`agent-lz`)

- VNet with `snet-aca` (Container Apps), `snet-pe` (private endpoints) and `snet-postgres`.
  Optional spoke-side peering to the platform hub; the hub side stays with the platform team.
- Private DNS zones created locally, or central zones reused with
  `createPrivateDnsZones=false` and `existingPrivateDnsZoneIds`.
- Log Analytics and workspace-based Application Insights.
- Identities: `id-opsagent` (agent), `id-opsagent-sbx` (code sandbox and cleanup job, rights on
  the sandbox subscription only), `id-opsagent-infra` (Neo4j and Langfuse apps read Key Vault).
- Key Vault (RBAC, private), ACR Premium (private), Service Bus with the `agent-triggers` queue.
- PostgreSQL Flexible 16, VNet-integrated, Entra auth plus a password login for Langfuse only.
  Databases `opsagent` (checkpoints, store, ops schema) and `langfuse`.
- Neo4j Community and Langfuse (web, worker, ClickHouse, Redis) on an internal Container Apps
  environment, with NFS Azure Files for Neo4j and ClickHouse data.
- ACA dynamic sessions pool (custom container) for the code sandbox. The image is a
  placeholder until `sandbox-image/` is built in M4.
- `caj-sandbox-cleanup`: a cron job every 30 minutes running `scripts/sandbox-cleanup.sh`.

### GitHub environment `opsagent`

Variables: `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`, `AZURE_SUBSCRIPTION_ID`,
`OPSAGENT_SANDBOX_SUBSCRIPTION_ID`, `OPSAGENT_LOCATION`, `OPSAGENT_VNET_PREFIX`,
`OPSAGENT_HUB_VNET_ID` (optional), `OPSAGENT_PG_ADMIN_GROUP_ID`, `OPSAGENT_PG_ADMIN_GROUP_NAME`,
`OPSAGENT_OWNER`, `OPSAGENT_COST_CENTER`, `OPSAGENT_SANDBOX_BUDGET`, `OPSAGENT_BUDGET_EMAILS`,
`OPSAGENT_BUDGET_START`.

Secrets (generate with `openssl rand -hex 32`): `PG_ADMIN_PASSWORD`, `NEO4J_PASSWORD`,
`LANGFUSE_NEXTAUTH_SECRET`, `LANGFUSE_SALT`, `LANGFUSE_ENCRYPTION_KEY`, `CLICKHOUSE_PASSWORD`,
`REDIS_PASSWORD`. They go straight into Key Vault; the agent never sees them.

## Known gaps (tracked in docs/backlog.md)

- Not yet deployed to Azure: templates build, lint and pass policy, but have not run what-if
  against a real subscription.
- Langfuse event and media upload to private blob storage is a TODO.
- Sandbox egress allow-list relies on the platform firewall; no NSG rules here yet.
- Neo4j backup (nightly `neo4j-admin dump`) is not in place yet.
- Service Bus Premium is the main fixed cost; Standard is cheaper but needs public access.
