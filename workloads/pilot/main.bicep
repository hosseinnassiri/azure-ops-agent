// Pilot reference workload "refapi": an internal HTTP API on Container Apps with a
// PostgreSQL Flexible Server database and a Key Vault, all private. It stands in for a
// typical app-team workload so the agent can learn the estate, find drift and ship dev
// changes against something realistic.
//
// One subscription-scope Deployment Stack per environment (stk-refapi-<env>), AVM only.
// The app has no secrets: it reaches Postgres and Key Vault with its managed identity.
targetScope = 'subscription'

metadata name = 'Pilot reference workload (refapi)'
metadata description = 'Internal API on Container Apps with private PostgreSQL and Key Vault.'

// ---------- Parameters ----------

@description('Workload name, used in resource names and the workload tag.')
@maxLength(8)
param workloadName string

@allowed(['dev', 'test'])
param environmentName string

param location string

@description('Address space for this environment\'s spoke VNet (/23 or larger). Must not overlap other spokes or the hub.')
param vnetAddressPrefix string

@description('Optional: hub VNet resource ID for spoke-side peering. The platform team owns the hub side.')
param hubVirtualNetworkResourceId string = ''

@description('Container image for the API. The default is a public hello-world image until the app team ships theirs.')
param apiImage string = 'mcr.microsoft.com/k8se/quickstart:latest'

@description('Port the API container listens on.')
param apiPort int = 80

@description('PostgreSQL compute SKU.')
param postgresSku string = 'Standard_B1ms'

@allowed(['Burstable', 'GeneralPurpose', 'MemoryOptimized'])
param postgresTier string = 'Burstable'

@minValue(1)
@maxValue(10)
param apiMaxReplicas int = 3

@description('Required tags. workload and environment are added from the parameters.')
param tags object

// ---------- Names ----------

var allTags = union(tags, { workload: workloadName, environment: environmentName })
var suffix = take(uniqueString(subscription().id, workloadName, environmentName), 6)
var names = {
  rg: 'rg-${workloadName}-${environmentName}'
  vnet: 'vnet-${workloadName}-${environmentName}'
  law: 'log-${workloadName}-${environmentName}'
  id: 'id-${workloadName}-${environmentName}'
  kv: 'kv-${workloadName}-${environmentName}-${suffix}'
  psql: 'psql-${workloadName}-${environmentName}-${suffix}'
  cae: 'cae-${workloadName}-${environmentName}'
  app: 'ca-${workloadName}-api'
}

var subnets = {
  aca: cidrSubnet(vnetAddressPrefix, 24, 0)
  pe: cidrSubnet(vnetAddressPrefix, 27, 8)
  postgres: cidrSubnet(vnetAddressPrefix, 28, 18)
}

var dnsZones = {
  keyVault: 'privatelink.vaultcore.azure.net'
  postgres: 'privatelink.postgres.database.azure.com'
}

// ---------- Resource group and network ----------

module rg 'br/public:avm/res/resources/resource-group:0.4.4' = {
  params: {
    name: names.rg
    location: location
    tags: allTags
  }
}

module vnet 'br/public:avm/res/network/virtual-network:0.10.2' = {
  scope: resourceGroup(names.rg)
  dependsOn: [rg]
  params: {
    name: names.vnet
    location: location
    tags: allTags
    addressPrefixes: [vnetAddressPrefix]
    subnets: [
      { name: 'snet-aca', addressPrefix: subnets.aca, delegation: 'Microsoft.App/environments' }
      { name: 'snet-pe', addressPrefix: subnets.pe }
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

module kvZone 'br/public:avm/res/network/private-dns-zone:0.8.1' = {
  scope: resourceGroup(names.rg)
  params: {
    name: dnsZones.keyVault
    tags: allTags
    virtualNetworkLinks: [{ virtualNetworkResourceId: vnet.outputs.resourceId, registrationEnabled: false }]
  }
}

module pgZone 'br/public:avm/res/network/private-dns-zone:0.8.1' = {
  scope: resourceGroup(names.rg)
  params: {
    name: dnsZones.postgres
    tags: allTags
    virtualNetworkLinks: [{ virtualNetworkResourceId: vnet.outputs.resourceId, registrationEnabled: false }]
  }
}

// ---------- Monitoring and identity ----------

module law 'br/public:avm/res/operational-insights/workspace:0.16.2' = {
  scope: resourceGroup(names.rg)
  dependsOn: [rg]
  params: {
    name: names.law
    location: location
    tags: allTags
    dataRetention: 30
  }
}

module appId 'br/public:avm/res/managed-identity/user-assigned-identity:0.6.0' = {
  scope: resourceGroup(names.rg)
  dependsOn: [rg]
  params: {
    name: names.id
    location: location
    tags: allTags
  }
}

// ---------- Key Vault ----------

module kv 'br/public:avm/res/key-vault/vault:0.15.0' = {
  scope: resourceGroup(names.rg)
  params: {
    name: names.kv
    location: location
    tags: allTags
    enableRbacAuthorization: true
    enablePurgeProtection: true
    softDeleteRetentionInDays: 7
    publicNetworkAccess: 'Disabled'
    networkAcls: { bypass: 'AzureServices', defaultAction: 'Deny' }
    privateEndpoints: [
      {
        subnetResourceId: '${vnet.outputs.resourceId}/subnets/snet-pe'
        privateDnsZoneGroup: {
          privateDnsZoneGroupConfigs: [{ privateDnsZoneResourceId: kvZone.outputs.resourceId }]
        }
      }
    ]
    roleAssignments: [
      {
        principalId: appId.outputs.principalId
        principalType: 'ServicePrincipal'
        roleDefinitionIdOrName: 'Key Vault Secrets User'
      }
    ]
    diagnosticSettings: [{ workspaceResourceId: law.outputs.resourceId }]
  }
}

// ---------- PostgreSQL (Entra auth only; the app identity is the admin for the POC) ----------

module psql 'br/public:avm/res/db-for-postgre-sql/flexible-server:0.16.2' = {
  scope: resourceGroup(names.rg)
  params: {
    name: names.psql
    location: location
    tags: allTags
    skuName: postgresSku
    tier: postgresTier
    availabilityZone: -1
    highAvailability: 'Disabled'
    version: '16'
    storageSizeGB: 32
    delegatedSubnetResourceId: '${vnet.outputs.resourceId}/subnets/snet-postgres'
    privateDnsZoneArmResourceId: pgZone.outputs.resourceId
    publicNetworkAccess: 'Disabled'
    authConfig: {
      activeDirectoryAuth: 'Enabled'
      passwordAuth: 'Disabled'
    }
    administrators: [
      {
        objectId: appId.outputs.principalId
        principalName: names.id
        principalType: 'ServicePrincipal'
      }
    ]
    databases: [{ name: 'app' }]
    diagnosticSettings: [{ workspaceResourceId: law.outputs.resourceId }]
  }
}

// ---------- Container Apps (internal) ----------

module cae 'br/public:avm/res/app/managed-environment:0.17.1' = {
  scope: resourceGroup(names.rg)
  params: {
    name: names.cae
    location: location
    tags: allTags
    internal: true
    infrastructureSubnetResourceId: '${vnet.outputs.resourceId}/subnets/snet-aca'
    infrastructureResourceGroupName: '${names.rg}-infra'
    zoneRedundant: false
    publicNetworkAccess: 'Disabled'
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsWorkspaceResourceId: law.outputs.resourceId
    }
    workloadProfiles: [{ name: 'Consumption', workloadProfileType: 'Consumption' }]
  }
}

module caeZone 'br/public:avm/res/network/private-dns-zone:0.8.1' = {
  scope: resourceGroup(names.rg)
  params: {
    name: cae.outputs.defaultDomain
    tags: allTags
    a: [{ name: '*', ttl: 300, aRecords: [{ ipv4Address: cae.outputs.staticIp! }] }]
    virtualNetworkLinks: [{ virtualNetworkResourceId: vnet.outputs.resourceId, registrationEnabled: false }]
  }
}

module api 'br/public:avm/res/app/container-app:0.23.1' = {
  scope: resourceGroup(names.rg)
  params: {
    name: names.app
    location: location
    tags: allTags
    environmentResourceId: cae.outputs.resourceId
    workloadProfileName: 'Consumption'
    managedIdentities: { userAssignedResourceIds: [appId.outputs.resourceId] }
    ingressExternal: true // reachable on the VNet only, because the environment is internal
    ingressTargetPort: apiPort
    ingressAllowInsecure: false
    scaleSettings: {
      minReplicas: 1
      maxReplicas: apiMaxReplicas
      rules: [{ name: 'http', http: { metadata: { concurrentRequests: '50' } } }]
    }
    containers: [
      {
        name: 'api'
        image: apiImage
        resources: { cpu: json('0.5'), memory: '1Gi' }
        env: [
          { name: 'AZURE_CLIENT_ID', value: appId.outputs.clientId }
          { name: 'PGHOST', value: psql.outputs.?fqdn ?? '' }
          { name: 'PGDATABASE', value: 'app' }
          { name: 'PGUSER', value: names.id }
          { name: 'PGSSLMODE', value: 'require' }
          { name: 'KEY_VAULT_URI', value: kv.outputs.uri }
        ]
        probes: [
          {
            type: 'Readiness'
            httpGet: { path: '/', port: apiPort }
            initialDelaySeconds: 5
            periodSeconds: 10
          }
        ]
      }
    ]
  }
  dependsOn: [caeZone]
}

// ---------- Outputs ----------

output resourceGroupName string = names.rg
output apiFqdn string = api.outputs.fqdn
output keyVaultUri string = kv.outputs.uri
output postgresFqdn string = psql.outputs.?fqdn ?? ''
output appIdentityClientId string = appId.outputs.clientId
