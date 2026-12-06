---
name: add-redis
description: Add a Redis cache to a workload. Uses Azure Managed Redis (Microsoft.Cache/redisEnterprise); Azure Cache for Redis Basic/Standard/Premium is retiring and blocked for new customers.
---

# Add Redis

Azure Cache for Redis (Basic, Standard, Premium) is retiring (creation blocked for new
customers since April 2026, retired September 2028). Use **Azure Managed Redis**:
`br/public:avm/res/cache/redis-enterprise`.

1. Find the latest module version: `opsagent-avm-versions cache/redis-enterprise` in the
   sandbox (`execute`). Pin that exact version.
2. Smallest non-HA SKU for dev/test (`Balanced_B0`, `highAvailability: 'Disabled'`). Put the
   SKU in a parameter; prod gets its value only if the request names prod.
3. Gate it like the database: `param redisEnabled bool = false`, set `true` in
   `dev.bicepparam` (and test only if asked). The credit is 50 USD a month: say the
   monthly cost in your rationale (check it with the user if unsure, do not guess).
4. Entra ID auth only: access keys off (`accessKeysAuthentication: 'Disabled'`), and give
   the app identity data access through the module's access policy assignment for
   `app.principalId`.
5. Network: data services must be private, and the POC has no private endpoints. Public
   access needs an entry in `policies/data/exceptions.yaml`, which agents cannot change.
   If the policy check denies it, stop and report that a human must add the exception.
6. Pass the host name to the app as an environment variable (`REDIS_HOST`), never a key.
7. Add a diagnostic setting to the workload's Log Analytics workspace.
8. Run `bicep_validate`, then hand over to the verifier. Ask for `include_database: false`
   (Redis does not need PostgreSQL in the sandbox).
