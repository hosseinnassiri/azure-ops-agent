// Ops Agent landing zone: everything the agent itself runs on (M0).
// Deployed as a subscription-scope Deployment Stack by .github/workflows/deploy-agent-lz.yml.
//
// Holds: VNet + private DNS, Log Analytics + App Insights, Key Vault, ACR, Service Bus,
// PostgreSQL Flexible (checkpoints, store, Langfuse DB), Neo4j Community on ACA,
// Langfuse (web, worker, ClickHouse, Redis) on ACA, an ACA dynamic sessions pool for the
// code sandbox, and the sandbox TTL cleanup job.
//
// The platform landing zone (hub, firewall, central DNS) is read-only: this template only
// peers to it when a hub VNet is given, and can reuse central private DNS zones.
targetScope = 'subscription'

metadata name = 'Ops Agent landing zone'
metadata description = 'Agent runtime: networking, data services, Neo4j, Langfuse, code sandbox pool.'

// ---------- Parameters ----------

@description('OPEN DECISION: Azure region for the agent landing zone.')
param location string

@description('Short environment name for the agent LZ itself, used in resource names.')
@maxLength(5)
param envName string = 'poc'

@description('Address space for the agent VNet. Must not overlap the platform hub or other spokes.')
param vnetAddressPrefix string

@description('Optional: hub VNet resource ID to peer to (spoke side only; the platform team owns the hub side).')
param hubVirtualNetworkResourceId string = ''

@description('Create private DNS zones locally. Set false when the platform LZ provides central zones.')
param createPrivateDnsZones bool = true

@description('Central private DNS zone resource IDs, required when createPrivateDnsZones is false.')
param existingPrivateDnsZoneIds privateDnsZoneIdsType?

@description('Required tags. workload, environment, owner, costCenter and managedBy are enforced by policy.')
param tags object

@description('Sandbox subscription ID that the TTL cleanup job sweeps.')
param sandboxSubscriptionId string

@description('Entra object ID of the group that administers PostgreSQL (Entra auth).')
param postgresEntraAdminObjectId string

@description('Display name of the Entra group that administers PostgreSQL.')
param postgresEntraAdminName string

@secure()
@description('PostgreSQL password auth is kept only for Langfuse, which needs a DSN. From a GitHub secret.')
param postgresAdminPassword string

@secure()
@description('Neo4j password. From a GitHub secret.')
param neo4jPassword string

@secure()
@description('Langfuse NEXTAUTH_SECRET. From a GitHub secret.')
param langfuseNextAuthSecret string

@secure()
@description('Langfuse SALT. From a GitHub secret.')
param langfuseSalt string

@secure()
@description('Langfuse ENCRYPTION_KEY (64 hex chars, `openssl rand -hex 32`). From a GitHub secret.')
param langfuseEncryptionKey string

@secure()
@description('ClickHouse password for Langfuse. From a GitHub secret.')
param clickhousePassword string

@secure()
@description('Redis password for Langfuse. From a GitHub secret.')
param redisPassword string

@description('Service Bus SKU. Premium is needed for private endpoints; Standard is cheaper but public.')
@allowed(['Standard', 'Premium'])
param serviceBusSku string = 'Premium'

@description('Container images. Pin by tag here, by digest once mirrored into ACR.')
param images object = {
  neo4j: 'docker.io/library/neo4j:2026.10.2-community'
  langfuseWeb: 'docker.io/langfuse/langfuse:4.89.0'
  langfuseWorker: 'docker.io/langfuse/langfuse-worker:4.89.0'
  clickhouse: 'docker.io/clickhouse/clickhouse-server:26.3.76.2'
  redis: 'docker.io/library/redis:8.4.8'
  azureCli: 'mcr.microsoft.com/azure-cli:2.93.0'
  // Placeholder until sandbox-image/ is built and pushed to ACR (M4).
  sandbox: 'mcr.microsoft.com/k8se/quickstart:latest'
}

// ---------- Types ----------

type privateDnsZoneIdsType = {
  keyVault: string
  postgres: string
  serviceBus: string
  blob: string
  file: string
  acr: string
}

// ---------- Names ----------

var suffix = uniqueString(subscription().id, envName, location)
var names = {
  rg: 'rg-opsagent-${envName}'
  vnet: 'vnet-opsagent-${envName}'
  law: 'log-opsagent-${envName}'
  appi: 'appi-opsagent-${envName}'
  kv: 'kv-opsagent-${take(suffix, 8)}'
  acr: 'cropsagent${take(suffix, 10)}'
  sb: 'sb-opsagent-${take(suffix, 8)}'
  psql: 'psql-opsagent-${take(suffix, 8)}'
  st: 'stopsagent${take(suffix, 12)}'
  cae: 'cae-opsagent-${envName}'
  pool: 'sp-opsagent-sandbox'
  idAgent: 'id-opsagent'
  idSandbox: 'id-opsagent-sbx'
  idInfra: 'id-opsagent-infra'
}

var privateDnsZoneNames = {
  keyVault: 'privatelink.vaultcore.azure.net'
  postgres: 'privatelink.postgres.database.azure.com'
  serviceBus: 'privatelink.servicebus.windows.net'
  blob: 'privatelink.blob.${environment().suffixes.storage}'
  file: 'privatelink.file.${environment().suffixes.storage}'
  acr: 'privatelink.azurecr.io'
}

var subnets = {
  aca: cidrSubnet(vnetAddressPrefix, 23, 0)
  pe: cidrSubnet(vnetAddressPrefix, 26, 8)
  postgres: cidrSubnet(vnetAddressPrefix, 28, 36)
}

// ---------- Resource group ----------

module rg 'br/public:avm/res/resources/resource-group:0.4.4' = {
  params: {
    name: names.rg
    location: location
    tags: tags
  }
}

// ---------- Network ----------

module vnet 'br/public:avm/res/network/virtual-network:0.10.2' = {
  scope: resourceGroup(names.rg)
  dependsOn: [rg]
  params: {
    name: names.vnet
    location: location
    tags: tags
    addressPrefixes: [vnetAddressPrefix]
    subnets: [
      {
        name: 'snet-aca'
        addressPrefix: subnets.aca
        delegation: 'Microsoft.App/environments'
      }
      {
        name: 'snet-pe'
        addressPrefix: subnets.pe
      }
      {
        name: 'snet-postgres'
        addressPrefix: subnets.postgres
        delegation: 'Microsoft.DBforPostgreSQL/flexibleServers'
      }
    ]
    peerings: empty(hubVirtualNetworkResourceId)
      ? []
      : [
          {
            remoteVirtualNetworkResourceId: hubVirtualNetworkResourceId
            allowForwardedTraffic: true
            useRemoteGateways: false
            remotePeeringEnabled: false
          }
        ]
  }
}

module dnsZones 'br/public:avm/res/network/private-dns-zone:0.8.1' = [
  for zone in items(privateDnsZoneNames): if (createPrivateDnsZones) {
    scope: resourceGroup(names.rg)
    dependsOn: [rg]
    params: {
      name: zone.value
      tags: tags
      virtualNetworkLinks: [
        {
          virtualNetworkResourceId: vnet.outputs.resourceId
          registrationEnabled: false
        }
      ]
    }
  }
]

var localZoneIds privateDnsZoneIdsType = {
  keyVault: localZoneId(names.rg, privateDnsZoneNames.keyVault)
  postgres: localZoneId(names.rg, privateDnsZoneNames.postgres)
  serviceBus: localZoneId(names.rg, privateDnsZoneNames.serviceBus)
  blob: localZoneId(names.rg, privateDnsZoneNames.blob)
  file: localZoneId(names.rg, privateDnsZoneNames.file)
  acr: localZoneId(names.rg, privateDnsZoneNames.acr)
}

var dnsZoneIds privateDnsZoneIdsType = createPrivateDnsZones ? localZoneIds : existingPrivateDnsZoneIds!

func localZoneId(rgName string, zoneName string) string =>
  resourceId(subscription().subscriptionId, rgName, 'Microsoft.Network/privateDnsZones', zoneName)

var peSubnetId = '${vnet.outputs.resourceId}/subnets/snet-pe'

// ---------- Monitoring ----------

module law 'br/public:avm/res/operational-insights/workspace:0.16.2' = {
  scope: resourceGroup(names.rg)
  dependsOn: [rg]
  params: {
    name: names.law
    location: location
    tags: tags
    dataRetention: 30
  }
}

module appi 'br/public:avm/res/insights/component:0.8.0' = {
  scope: resourceGroup(names.rg)
  params: {
    name: names.appi
    location: location
    tags: tags
    workspaceResourceId: law.outputs.resourceId
  }
}

// ---------- Identities ----------

module idAgent 'br/public:avm/res/managed-identity/user-assigned-identity:0.6.0' = {
  scope: resourceGroup(names.rg)
  dependsOn: [rg]
  params: {
    name: names.idAgent
    location: location
    tags: tags
  }
}

module idSandbox 'br/public:avm/res/managed-identity/user-assigned-identity:0.6.0' = {
  scope: resourceGroup(names.rg)
  dependsOn: [rg]
  params: {
    name: names.idSandbox
    location: location
    tags: tags
  }
}

module idInfra 'br/public:avm/res/managed-identity/user-assigned-identity:0.6.0' = {
  scope: resourceGroup(names.rg)
  dependsOn: [rg]
  params: {
    name: names.idInfra
    location: location
    tags: tags
  }
}

// ---------- Key Vault (secrets the platform injects; never read by the LLM) ----------

module kv 'br/public:avm/res/key-vault/vault:0.15.0' = {
  scope: resourceGroup(names.rg)
  dependsOn: [dnsZones]
  params: {
    name: names.kv
    location: location
    tags: tags
    enableRbacAuthorization: true
    enablePurgeProtection: true
    softDeleteRetentionInDays: 30
    publicNetworkAccess: 'Disabled'
    networkAcls: { bypass: 'AzureServices', defaultAction: 'Deny' }
    privateEndpoints: [
      {
        subnetResourceId: peSubnetId
        privateDnsZoneGroup: {
          privateDnsZoneGroupConfigs: [{ privateDnsZoneResourceId: dnsZoneIds.keyVault }]
        }
      }
    ]
    secrets: [
      { name: 'postgres-admin-password', value: postgresAdminPassword }
      { name: 'neo4j-password', value: neo4jPassword }
      { name: 'neo4j-auth', value: 'neo4j/${neo4jPassword}' }
      { name: 'langfuse-nextauth-secret', value: langfuseNextAuthSecret }
      { name: 'langfuse-salt', value: langfuseSalt }
      { name: 'langfuse-encryption-key', value: langfuseEncryptionKey }
      { name: 'clickhouse-password', value: clickhousePassword }
      { name: 'redis-password', value: redisPassword }
      {
        name: 'langfuse-database-url'
        value: 'postgresql://opsadmin:${uriComponent(postgresAdminPassword)}@${names.psql}.postgres.database.azure.com:5432/langfuse?sslmode=require'
      }
    ]
    roleAssignments: [
      {
        principalId: idInfra.outputs.principalId
        principalType: 'ServicePrincipal'
        roleDefinitionIdOrName: 'Key Vault Secrets User'
      }
      {
        principalId: idAgent.outputs.principalId
        principalType: 'ServicePrincipal'
        roleDefinitionIdOrName: 'Key Vault Secrets User'
      }
    ]
    diagnosticSettings: [{ workspaceResourceId: law.outputs.resourceId }]
  }
}

// ---------- Container registry ----------

module acr 'br/public:avm/res/container-registry/registry:0.13.3' = {
  scope: resourceGroup(names.rg)
  dependsOn: [dnsZones]
  params: {
    name: names.acr
    location: location
    tags: tags
    acrSku: 'Premium'
    acrAdminUserEnabled: false
    publicNetworkAccess: 'Disabled'
    privateEndpoints: [
      {
        subnetResourceId: peSubnetId
        privateDnsZoneGroup: {
          privateDnsZoneGroupConfigs: [{ privateDnsZoneResourceId: dnsZoneIds.acr }]
        }
      }
    ]
    roleAssignments: [
      {
        principalId: idAgent.outputs.principalId
        principalType: 'ServicePrincipal'
        roleDefinitionIdOrName: 'AcrPull'
      }
      {
        principalId: idInfra.outputs.principalId
        principalType: 'ServicePrincipal'
        roleDefinitionIdOrName: 'AcrPull'
      }
    ]
    diagnosticSettings: [{ workspaceResourceId: law.outputs.resourceId }]
  }
}

// ---------- Service Bus (agent-triggers queue) ----------

module sb 'br/public:avm/res/service-bus/namespace:0.17.2' = {
  scope: resourceGroup(names.rg)
  dependsOn: [dnsZones]
  params: {
    name: names.sb
    location: location
    tags: tags
    skuObject: { name: serviceBusSku, capacity: serviceBusSku == 'Premium' ? 1 : 0 }
    disableLocalAuth: true
    publicNetworkAccess: serviceBusSku == 'Premium' ? 'Disabled' : 'Enabled'
    privateEndpoints: serviceBusSku == 'Premium'
      ? [
          {
            subnetResourceId: peSubnetId
            privateDnsZoneGroup: {
              privateDnsZoneGroupConfigs: [{ privateDnsZoneResourceId: dnsZoneIds.serviceBus }]
            }
          }
        ]
      : []
    queues: [
      {
        name: 'agent-triggers'
        maxDeliveryCount: 5
        lockDuration: 'PT5M'
        requiresDuplicateDetection: true
        duplicateDetectionHistoryTimeWindow: 'PT1H'
        deadLetteringOnMessageExpiration: true
      }
    ]
    roleAssignments: [
      {
        principalId: idAgent.outputs.principalId
        principalType: 'ServicePrincipal'
        roleDefinitionIdOrName: 'Azure Service Bus Data Receiver'
      }
      {
        principalId: idAgent.outputs.principalId
        principalType: 'ServicePrincipal'
        roleDefinitionIdOrName: 'Azure Service Bus Data Sender'
      }
    ]
    diagnosticSettings: [{ workspaceResourceId: law.outputs.resourceId }]
  }
}

// ---------- PostgreSQL Flexible (checkpointer, store, ops schema, Langfuse) ----------

module psql 'br/public:avm/res/db-for-postgre-sql/flexible-server:0.16.2' = {
  scope: resourceGroup(names.rg)
  dependsOn: [dnsZones]
  params: {
    name: names.psql
    location: location
    tags: tags
    skuName: 'Standard_B2s'
    tier: 'Burstable'
    availabilityZone: -1
    highAvailability: 'Disabled'
    version: '16'
    storageSizeGB: 32
    delegatedSubnetResourceId: '${vnet.outputs.resourceId}/subnets/snet-postgres'
    privateDnsZoneArmResourceId: dnsZoneIds.postgres
    publicNetworkAccess: 'Disabled'
    authConfig: {
      activeDirectoryAuth: 'Enabled'
      passwordAuth: 'Enabled'
    }
    administratorLogin: 'opsadmin'
    administratorLoginPassword: postgresAdminPassword
    administrators: [
      {
        objectId: postgresEntraAdminObjectId
        principalName: postgresEntraAdminName
        principalType: 'Group'
      }
    ]
    databases: [
      { name: 'opsagent' }
      { name: 'langfuse' }
    ]
    diagnosticSettings: [{ workspaceResourceId: law.outputs.resourceId }]
  }
}

// ---------- Storage (Azure Files NFS for Neo4j and ClickHouse, blob for Langfuse) ----------

module st 'br/public:avm/res/storage/storage-account:0.33.3' = {
  scope: resourceGroup(names.rg)
  dependsOn: [dnsZones]
  params: {
    name: names.st
    location: location
    tags: tags
    kind: 'FileStorage'
    skuName: 'Premium_LRS'
    // NFS shares require secure transfer off; traffic stays on the private endpoint.
    supportsHttpsTrafficOnly: false
    allowSharedKeyAccess: true
    publicNetworkAccess: 'Disabled'
    networkAcls: { bypass: 'AzureServices', defaultAction: 'Deny' }
    fileServices: {
      shares: [
        { name: 'neo4j-data', enabledProtocols: 'NFS', shareQuota: 100, rootSquash: 'NoRootSquash' }
        { name: 'clickhouse-data', enabledProtocols: 'NFS', shareQuota: 100, rootSquash: 'NoRootSquash' }
      ]
    }
    privateEndpoints: [
      {
        service: 'file'
        subnetResourceId: peSubnetId
        privateDnsZoneGroup: {
          privateDnsZoneGroupConfigs: [{ privateDnsZoneResourceId: dnsZoneIds.file }]
        }
      }
    ]
  }
}

// ---------- Container Apps environment ----------

module cae 'br/public:avm/res/app/managed-environment:0.17.1' = {
  scope: resourceGroup(names.rg)
  params: {
    name: names.cae
    location: location
    tags: tags
    internal: true
    infrastructureSubnetResourceId: '${vnet.outputs.resourceId}/subnets/snet-aca'
    infrastructureResourceGroupName: '${names.rg}-infra'
    zoneRedundant: false
    publicNetworkAccess: 'Disabled'
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsWorkspaceResourceId: law.outputs.resourceId
    }
    workloadProfiles: [
      { name: 'Consumption', workloadProfileType: 'Consumption' }
    ]
    storages: [
      { kind: 'NFS', name: 'neo4j-data', storageAccountName: st.outputs.name, accessMode: 'ReadWrite' }
      { kind: 'NFS', name: 'clickhouse-data', storageAccountName: st.outputs.name, accessMode: 'ReadWrite' }
    ]
  }
}

// ACA internal environments need a private zone for their default domain.
module caeDns 'br/public:avm/res/network/private-dns-zone:0.8.1' = {
  scope: resourceGroup(names.rg)
  params: {
    name: cae.outputs.defaultDomain
    tags: tags
    a: [
      { name: '*', ttl: 300, aRecords: [{ ipv4Address: cae.outputs.staticIp! }] }
    ]
    virtualNetworkLinks: [
      { virtualNetworkResourceId: vnet.outputs.resourceId, registrationEnabled: false }
    ]
  }
}

// ---------- Neo4j Community (estate graph + episodic memory) ----------

module neo4j 'modules/neo4j.bicep' = {
  scope: resourceGroup(names.rg)
  params: {
    location: location
    tags: tags
    environmentResourceId: cae.outputs.resourceId
    identityResourceId: idInfra.outputs.resourceId
    keyVaultUri: kv.outputs.uri
    image: images.neo4j
    storageName: 'neo4j-data'
  }
}

// ---------- Langfuse (tracing, datasets, evals) ----------

module langfuse 'modules/langfuse.bicep' = {
  scope: resourceGroup(names.rg)
  params: {
    location: location
    tags: tags
    environmentResourceId: cae.outputs.resourceId
    environmentDefaultDomain: cae.outputs.defaultDomain
    identityResourceId: idInfra.outputs.resourceId
    keyVaultUri: kv.outputs.uri
    images: images
    clickhouseStorageName: 'clickhouse-data'
  }
  dependsOn: [psql]
}

// ---------- Code sandbox: ACA dynamic sessions (custom container) ----------

module sessionPool 'br/public:avm/res/app/session-pool:0.3.0' = {
  scope: resourceGroup(names.rg)
  params: {
    name: names.pool
    location: location
    tags: tags
    containerType: 'CustomContainer'
    poolManagementType: 'Dynamic'
    environmentResourceId: cae.outputs.resourceId
    customContainerTemplate: {
      containers: [
        {
          name: 'sandbox'
          image: images.sandbox
          resources: { cpu: json('1.0'), memory: '2Gi' }
        }
      ]
      ingress: { targetPort: 80 }
    }
    dynamicPoolConfiguration: {
      lifecycleConfiguration: { cooldownPeriodInSeconds: 600, lifecycleType: 'Timed' }
    }
    scaleConfiguration: { maxConcurrentSessions: 10, readySessionInstances: 1 }
    // Egress is filtered by the platform firewall / NSG allow-list (ARM, GitHub, Learn, mirrors).
    sessionNetworkConfiguration: { status: 'EgressEnabled' }
    managedIdentitySettings: [{ identity: idSandbox.outputs.resourceId, lifecycle: 'Main' }]
    roleAssignments: [
      {
        principalId: idAgent.outputs.principalId
        principalType: 'ServicePrincipal'
        roleDefinitionIdOrName: 'Azure ContainerApps Session Executor'
      }
    ]
  }
}

// ---------- Sandbox TTL cleanup (every 30 minutes, FR-13) ----------

module cleanup 'modules/sandbox-cleanup-job.bicep' = {
  scope: resourceGroup(names.rg)
  params: {
    location: location
    tags: tags
    environmentResourceId: cae.outputs.resourceId
    identityResourceId: idSandbox.outputs.resourceId
    identityClientId: idSandbox.outputs.clientId
    sandboxSubscriptionId: sandboxSubscriptionId
    image: images.azureCli
  }
}

// ---------- Outputs (no secrets) ----------

output resourceGroupName string = names.rg
output agentIdentityPrincipalId string = idAgent.outputs.principalId
output agentIdentityClientId string = idAgent.outputs.clientId
output sandboxIdentityPrincipalId string = idSandbox.outputs.principalId
output keyVaultUri string = kv.outputs.uri
output containerRegistryLoginServer string = acr.outputs.loginServer
output serviceBusNamespace string = sb.outputs.name
output postgresFqdn string = psql.outputs.?fqdn ?? ''
output neo4jBoltUri string = neo4j.outputs.boltUri
output langfuseUrl string = langfuse.outputs.url
output sessionPoolEndpoint string = sessionPool.outputs.managementEndpoint
output applicationInsightsConnectionString string = appi.outputs.connectionString
