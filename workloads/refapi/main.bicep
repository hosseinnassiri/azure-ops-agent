// Reference workload "refapi": an HTTP API on Container Apps with an Azure SQL database and a
// Key Vault. It stands in for a typical app-team workload so the agent can learn the estate,
// find drift, and ship changes through dev, test and prod.
//
// One resource-group Deployment Stack per environment: stk-refapi-<env> in rg-refapi-<env>,
// deployed by deploy-refapi as id-deploy-refapi-<env> (Contributor on that group only).
// The app identity id-refapi-<env> and its Key Vault role are created outside the stack by
// vending (infra/bootstrap for now), so this template needs no role assignment rights.
//
// Lean for the POC (Visual Studio credit): no VNet or private endpoints. Key Vault and SQL use
// public endpoints with Entra ID auth only (exception in policies/data/exceptions.yaml), SQL
// uses the free offer (pauses when the monthly free limit is used), and the app scales to zero.
targetScope = 'resourceGroup'

metadata name = 'Reference workload (refapi)'
metadata description = 'API on Container Apps with Azure SQL (Entra only) and Key Vault.'

// ---------- Parameters ----------

@description('Workload name, used in resource names and the workload tag.')
@maxLength(8)
param workloadName string

@allowed(['dev', 'test', 'prod'])
param environmentName string

param location string = resourceGroup().location

@description('Container image for the API. A public hello-world image until the app team ships theirs.')
param apiImage string = 'mcr.microsoft.com/k8se/quickstart:latest'

@description('Port the API container listens on.')
param apiPort int = 80

@minValue(0)
@maxValue(10)
param apiMinReplicas int = 0

@minValue(1)
@maxValue(10)
param apiMaxReplicas int = 2

@description('Deploy the PostgreSQL server. About 15-19 USD a month each (Burstable B1ms + 32 GB), so the POC turns it on in dev only.')
param databaseEnabled bool = true

@description('PostgreSQL Flexible Server SKU (Burstable tier).')
param databaseSku string = 'Standard_B1ms'

@description('Log Analytics daily ingestion cap in GB.')
param logDailyQuotaGb string = '0.05'

@description('Required tags. workload and environment are added from the parameters.')
param tags object

// ---------- Names ----------

var allTags = union(tags, { workload: workloadName, environment: environmentName })
var suffix = take(uniqueString(resourceGroup().id), 6)
var names = {
  law: 'log-${workloadName}-${environmentName}'
  id: 'id-${workloadName}-${environmentName}'
  kv: 'kv-${workloadName}-${environmentName}-${suffix}'
  pg: 'psql-${workloadName}-${environmentName}-${suffix}'
  db: 'app'
  cae: 'cae-${workloadName}-${environmentName}'
  app: 'ca-${workloadName}-api'
}

// ---------- Identity (created by vending, outside this stack) ----------

resource appId 'Microsoft.ManagedIdentity/userAssignedIdentities@2024-11-30' existing = {
  name: names.id
}

// ---------- Monitoring ----------

module law 'br/public:avm/res/operational-insights/workspace:0.16.2' = {
  params: {
    name: names.law
    location: location
    tags: allTags
    dataRetention: 30
    dailyQuotaGb: logDailyQuotaGb
  }
}

// ---------- Key Vault ----------

module kv 'br/public:avm/res/key-vault/vault:0.15.0' = {
  params: {
    name: names.kv
    location: location
    tags: allTags
    sku: 'standard'
    enableRbacAuthorization: true
    enablePurgeProtection: true
    softDeleteRetentionInDays: 7
    publicNetworkAccess: 'Enabled' // exception: no private endpoints in the POC
    networkAcls: { bypass: 'AzureServices', defaultAction: 'Allow' }
    diagnosticSettings: [{ workspaceResourceId: law.outputs.resourceId }]
  }
}

// ---------- PostgreSQL Flexible Server (Entra ID only; the app identity is the admin for the POC) ----------
// Azure SQL replaced 2026-12-06: the POC subscription can't create SQL servers in Canada Central
// (ProvisioningDisabled).

module pg 'br/public:avm/res/db-for-postgre-sql/flexible-server:0.16.2' = if (databaseEnabled) {
  params: {
    name: names.pg
    location: location
    tags: allTags
    skuName: databaseSku
    tier: 'Burstable'
    availabilityZone: -1
    highAvailability: 'Disabled'
    geoRedundantBackup: 'Disabled'
    backupRetentionDays: 7
    storageSizeGB: 32
    autoGrow: 'Disabled'
    version: '16'
    // Defender for open-source databases is billed per server; off for the POC.
    serverThreatProtection: 'Disabled'
    enableAdvancedThreatProtection: false
    // Entra ID only: no administratorLogin/password.
    authConfig: { activeDirectoryAuth: 'Enabled', passwordAuth: 'Disabled', tenantId: tenant().tenantId }
    administrators: [
      {
        objectId: appId.properties.principalId
        principalName: names.id
        principalType: 'ServicePrincipal'
      }
    ]
    // Public endpoint (exception: no private endpoints in the POC). 0.0.0.0 lets Azure
    // services in (Container Apps egress has no fixed IP without a VNet).
    firewallRules: [{ name: 'AllowAllAzureServices', startIpAddress: '0.0.0.0', endIpAddress: '0.0.0.0' }]
    databases: [{ name: names.db }]
  }
}

// ---------- Container Apps ----------

module cae 'br/public:avm/res/app/managed-environment:0.17.1' = {
  params: {
    name: names.cae
    location: location
    tags: allTags
    zoneRedundant: false
    publicNetworkAccess: 'Enabled'
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsWorkspaceResourceId: law.outputs.resourceId
    }
    workloadProfiles: [{ name: 'Consumption', workloadProfileType: 'Consumption' }]
  }
}

module api 'br/public:avm/res/app/container-app:0.23.1' = {
  params: {
    name: names.app
    location: location
    tags: allTags
    environmentResourceId: cae.outputs.resourceId
    workloadProfileName: 'Consumption'
    managedIdentities: { userAssignedResourceIds: [appId.id] }
    ingressExternal: true
    ingressTargetPort: apiPort
    ingressAllowInsecure: false
    scaleSettings: {
      minReplicas: apiMinReplicas
      maxReplicas: apiMaxReplicas
      rules: [{ name: 'http', http: { metadata: { concurrentRequests: '50' } } }]
    }
    containers: [
      {
        name: 'api'
        image: apiImage
        resources: { cpu: json('0.25'), memory: '0.5Gi' }
        env: [
          { name: 'AZURE_CLIENT_ID', value: appId.properties.clientId }
          { name: 'PGHOST', value: databaseEnabled ? (pg!.outputs.?fqdn ?? '') : '' }
          { name: 'PGDATABASE', value: names.db }
          { name: 'PGUSER', value: names.id }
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
}

// ---------- Outputs (read by the post-deploy check) ----------

output apiUrl string = 'https://${api.outputs.fqdn}'
output keyVaultUri string = kv.outputs.uri
output databaseFqdn string = databaseEnabled ? (pg!.outputs.?fqdn ?? '') : ''
output appIdentityClientId string = appId.properties.clientId
