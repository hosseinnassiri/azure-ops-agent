// Agent landing zone for the local-first POC: only the Azure pieces the agent calls while it
// runs on your machine. Deployed into rg-opsagent as the resource-group Deployment Stack
// stk-opsagent, by deploy-agent-lz as id-deploy-opsagent.
//
// Lean on purpose (Visual Studio credit, 50 a month): no VNet, NAT Gateway or private
// endpoints. Services use public endpoints with Entra ID auth only (local auth disabled),
// recorded as an exception in policies/data/exceptions.yaml. The agent's role assignments on
// these resources are made once by infra/bootstrap, at resource-group scope.
//
// Postgres, Neo4j CE and Langfuse run locally in Docker Compose (local/). Hosting them in
// Azure comes after the POC; see the "Next" section of the plan.
targetScope = 'resourceGroup'

metadata name = 'Ops Agent landing zone (rg-opsagent)'
metadata description = 'Key Vault, Service Bus alert queue, Foundry models and Log Analytics.'

param location string = resourceGroup().location

@description('Log Analytics daily ingestion cap in GB (string, decimals allowed). Keeps cost bounded.')
param logDailyQuotaGb string = '0.1'

@description('Foundry model deployments. Names are what OPSAGENT_MODEL_* settings point to.')
param modelDeployments array

@description('Required tags. workload and environment are fixed here.')
param tags object

var allTags = union(tags, { workload: 'opsagent', environment: 'poc' })
var suffix = take(uniqueString(resourceGroup().id), 6)
var names = {
  law: 'log-opsagent'
  kv: 'kv-opsagent-${suffix}'
  sb: 'sbns-opsagent-${suffix}'
  foundry: 'aif-opsagent-${suffix}'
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

// ---------- Key Vault (agent secrets, e.g. the GitHub App private key) ----------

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

// ---------- Service Bus: Azure Monitor alerts wait here until the agent starts ----------

module sb 'br/public:avm/res/service-bus/namespace:0.17.2' = {
  params: {
    name: names.sb
    location: location
    tags: allTags
    skuObject: { name: 'Basic' }
    zoneRedundant: false
    disableLocalAuth: true
    publicNetworkAccess: 'Enabled' // Basic tier has no private endpoints
    queues: [
      {
        name: 'agent-triggers'
        maxDeliveryCount: 5
        defaultMessageTimeToLive: 'P7D'
        deadLetteringOnMessageExpiration: true
        lockDuration: 'PT5M'
      }
    ]
  }
}

// ---------- Microsoft Foundry (AI Services account with model deployments) ----------

module foundry 'br/public:avm/res/cognitive-services/account:0.19.3' = {
  params: {
    name: names.foundry
    location: location
    tags: allTags
    kind: 'AIServices'
    sku: 'S0'
    customSubDomainName: names.foundry
    allowProjectManagement: true
    disableLocalAuth: true
    publicNetworkAccess: 'Enabled' // exception: no private endpoints in the POC
    restrictOutboundNetworkAccess: false
    managedIdentities: { systemAssigned: true }
    deployments: modelDeployments
    diagnosticSettings: [{ workspaceResourceId: law.outputs.resourceId }]
  }
}

// ---------- Outputs (copied into local/.env by scripts/local-env.sh) ----------

output keyVaultUri string = kv.outputs.uri
output serviceBusNamespace string = '${sb.outputs.name}.servicebus.windows.net'
output serviceBusQueue string = 'agent-triggers'
output foundryEndpoint string = foundry.outputs.endpoint
output foundryOpenAiEndpoint string = 'https://${names.foundry}.openai.azure.com/'
output logAnalyticsWorkspaceId string = law.outputs.logAnalyticsWorkspaceId
output logAnalyticsResourceId string = law.outputs.resourceId
