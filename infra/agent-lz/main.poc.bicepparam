using 'main.bicep'

// Values marked OPEN are POC decisions not made yet (docs/open-decisions.md).
// Secrets come from GitHub environment secrets through readEnvironmentVariable, never from Git.

param location = readEnvironmentVariable('OPSAGENT_LOCATION', 'swedencentral') // OPEN: region
param envName = 'poc'
param vnetAddressPrefix = readEnvironmentVariable('OPSAGENT_VNET_PREFIX', '10.250.0.0/22') // OPEN: IPAM from the platform team
param hubVirtualNetworkResourceId = readEnvironmentVariable('OPSAGENT_HUB_VNET_ID', '')
param createPrivateDnsZones = true
param sandboxSubscriptionId = readEnvironmentVariable('OPSAGENT_SANDBOX_SUBSCRIPTION_ID', '00000000-0000-0000-0000-000000000000')
param postgresEntraAdminObjectId = readEnvironmentVariable('OPSAGENT_PG_ADMIN_GROUP_ID', '00000000-0000-0000-0000-000000000000')
param postgresEntraAdminName = readEnvironmentVariable('OPSAGENT_PG_ADMIN_GROUP_NAME', 'sg-opsagent-pg-admins')

param tags = {
  workload: 'opsagent'
  environment: 'poc'
  owner: readEnvironmentVariable('OPSAGENT_OWNER', 'TBD') // OPEN: POC team
  costCenter: readEnvironmentVariable('OPSAGENT_COST_CENTER', 'TBD') // OPEN: budget
  managedBy: 'bicep-stack'
}

param postgresAdminPassword = readEnvironmentVariable('PG_ADMIN_PASSWORD', '')
param neo4jPassword = readEnvironmentVariable('NEO4J_PASSWORD', '')
param langfuseNextAuthSecret = readEnvironmentVariable('LANGFUSE_NEXTAUTH_SECRET', '')
param langfuseSalt = readEnvironmentVariable('LANGFUSE_SALT', '')
param langfuseEncryptionKey = readEnvironmentVariable('LANGFUSE_ENCRYPTION_KEY', '')
param clickhousePassword = readEnvironmentVariable('CLICKHOUSE_PASSWORD', '')
param redisPassword = readEnvironmentVariable('REDIS_PASSWORD', '')
