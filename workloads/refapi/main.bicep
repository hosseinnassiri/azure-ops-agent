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

@description('Use the Azure SQL free offer (up to 10 databases per subscription).')
param sqlUseFreeLimit bool = true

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
  sql: 'sql-${workloadName}-${environmentName}-${suffix}'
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

// ---------- Azure SQL (Entra ID only; the app identity is the admin for the POC) ----------

module sql 'br/public:avm/res/sql/server:0.23.2' = {
  params: {
    name: names.sql
    location: location
    tags: allTags
    minimalTlsVersion: '1.2'
    publicNetworkAccess: 'Enabled' // exception: no private endpoints in the POC
    administrators: {
      administratorType: 'ActiveDirectory'
      azureADOnlyAuthentication: true
      login: names.id
      sid: appId.properties.principalId
      principalType: 'Application'
      tenantId: tenant().tenantId
    }
    // 0.0.0.0 lets Azure services in (Container Apps egress has no fixed IP without a VNet).
    firewallRules: [{ name: 'AllowAllWindowsAzureIps', startIpAddress: '0.0.0.0', endIpAddress: '0.0.0.0' }]
    databases: [
      {
        name: names.db
        availabilityZone: -1
        zoneRedundant: false
        sku: { name: 'GP_S_Gen5', tier: 'GeneralPurpose', family: 'Gen5', capacity: 2 }
        minCapacity: '0.5'
        autoPauseDelay: 60
        maxSizeBytes: 34359738368
        useFreeLimit: sqlUseFreeLimit
        freeLimitExhaustionBehavior: sqlUseFreeLimit ? 'AutoPause' : null
        requestedBackupStorageRedundancy: 'Local'
      }
    ]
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
          { name: 'SQL_SERVER', value: sql.outputs.fullyQualifiedDomainName }
          { name: 'SQL_DATABASE', value: names.db }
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
output sqlServerFqdn string = sql.outputs.fullyQualifiedDomainName
output appIdentityClientId string = appId.properties.clientId
