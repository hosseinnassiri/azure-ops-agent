// Agent landing zone for the local-first POC: only the Azure pieces the agent calls while it
// runs on your machine. Deployed into rg-opsagent as the resource-group Deployment Stack
// stk-opsagent, by deploy-agent-lz as id-deploy-opsagent.
//
// Lean on purpose (Visual Studio credit, 50 a month): no VNet, NAT Gateway or private
// endpoints. Services use public endpoints with Entra ID auth only (local auth disabled),
// recorded as an exception in policies/data/exceptions.yaml. The agent's role assignments on
// these resources are made once by infra/bootstrap, at resource-group scope.
//
// The agent itself (M8, agentHosting): Container Apps jobs from agent-config/jobs.yaml, an
// event job on the agent-triggers queue and Neo4j CE, in the Consumption environment
// cae-opsagent, as the managed identity id-opsagent (infra/bootstrap). Postgres and Langfuse
// stay in Docker Compose on the PC (local/).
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

@description('Run the agent in Azure (M8): Container Apps environment, jobs, Neo4j and the state share. Needs infra/bootstrap with id-opsagent and the Key Vault secrets of scripts/agent-azure-secrets.sh.')
param agentHosting bool = false

@description('Agent image (images/agent, pushed by agent-image.yml). The :main tag means every job execution runs the latest main.')
param agentImage string = 'ghcr.io/hosseinnassiri/opsagent:main'

@description('Neo4j CE image; the same major version as local/docker-compose.yml.')
param neo4jImage string = 'docker.io/neo4j:5-community'

@description('GitHub App the agent acts as in Azure (pull requests, issues). Empty: GitHub calls fail until it is set.')
param githubAppId string = ''

@description('Installation of that GitHub App on this repository.')
param githubAppInstallationId string = ''

@description('Durable run state in Azure (M10 slice 1): a serverless Cosmos DB for NoSQL account for checkpoints, the store, the thread registry, run records and the pause flag. Needs agentHosting.')
param agentState bool = false

@description('GitHub webhook receiver ca-opsagent-hooks (M10 slice 3b): a scale-to-zero Container App that checks the webhook signature and queues /commands. Needs agentHosting and the Key Vault secret github-webhook-secret (scripts/agent-azure-secrets.sh).')
param agentHooks bool = false

@description('Receiver image. deploy-agent-lz pins the sha tag, like the agent image.')
param hooksImage string = 'ghcr.io/hosseinnassiri/opsagent-hooks:main'

@description('Extra principals (object IDs) with Cosmos DB data access, for example sp-opsagent-local so `opsagent pause` on the PC reaches the jobs.')
param cosmosDataPrincipalIds array = []

@description('Pause the scheduled and event jobs without deleting them (cost saving): the cron jobs get a date that only comes on 29 February, and the event job waits for a million queued messages. Messages stay queued. Set back to false to resume.')
param jobsPaused bool = false

@description('Monthly model-spend cap (CAD) for the agent jobs, from the ledger on the state share. A run does not start once the month reached it.')
param monthlyModelCost string = '15'

var allTags = union(tags, { workload: 'opsagent', environment: 'poc' })
var suffix = take(uniqueString(resourceGroup().id), 6)
var names = {
  law: 'log-opsagent'
  kv: 'kv-opsagent-${suffix}'
  sb: 'sbns-opsagent-${suffix}'
  foundry: 'aif-opsagent-${suffix}'
  st: 'stopsagent${suffix}'
  cae: 'cae-opsagent'
  neo4j: 'ca-neo4j'
  hooks: 'ca-opsagent-hooks'
  cosmos: 'cosmos-opsagent-${suffix}'
}
var withState = agentHosting && agentState
var withHooks = agentHosting && agentHooks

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

// ---------- The agent in Azure (M8) ----------

// Created by infra/bootstrap, which also lets id-deploy-opsagent assign it (Managed Identity
// Operator) and gives it the agent's rights plus Service Bus Data Owner on the queue (the
// event job's scale rule reads the queue length, which needs Manage).
resource agentId 'Microsoft.ManagedIdentity/userAssignedIdentities@2024-11-30' existing = if (agentHosting) {
  name: 'id-opsagent'
  scope: resourceGroup('rg-opsagent-identity')
}

// Azure Files for what must outlive a job execution: the model-spend ledger and job logs
// (share opsagent-state) and Neo4j's store (share neo4j-data). Container Apps mounts SMB
// shares with the account key, so shared key access stays on (exception in exceptions.yaml).
module st 'br/public:avm/res/storage/storage-account:0.33.4' = if (agentHosting) {
  params: {
    name: names.st
    location: location
    tags: allTags
    kind: 'StorageV2'
    skuName: 'Standard_LRS'
    allowSharedKeyAccess: true
    allowBlobPublicAccess: false
    minimumTlsVersion: 'TLS1_2'
    publicNetworkAccess: 'Enabled' // exception: no private endpoints in the POC
    networkAcls: { bypass: 'AzureServices', defaultAction: 'Allow' }
    fileServices: {
      shareDeleteRetentionPolicy: { enabled: true, days: 7 }
      shares: [
        { name: 'opsagent-state', shareQuota: 5, accessTier: 'TransactionOptimized' }
        { name: 'neo4j-data', shareQuota: 10, accessTier: 'TransactionOptimized' }
      ]
    }
  }
}

module cae 'br/public:avm/res/app/managed-environment:0.17.1' = if (agentHosting) {
  params: {
    name: names.cae
    location: location
    tags: allTags
    zoneRedundant: false
    publicNetworkAccess: 'Enabled'
    // azure-monitor, not log-analytics: the workspace has local (shared key) auth off, which
    // silently drops the classic log-analytics feed. Logs land in ContainerAppConsoleLogs and
    // ContainerAppSystemLogs (resource-specific tables, columns without _s suffixes).
    appLogsConfiguration: { destination: 'azure-monitor' }
    diagnosticSettings: [
      {
        name: 'to-law'
        workspaceResourceId: law.outputs.resourceId
        logAnalyticsDestinationType: 'Dedicated'
        logCategoriesAndGroups: [{ category: 'ContainerAppConsoleLogs' }, { category: 'ContainerAppSystemLogs' }]
        metricCategories: []
      }
    ]
    workloadProfiles: [{ name: 'Consumption', workloadProfileType: 'Consumption' }]
    storages: [
      { name: 'opsagent-state', kind: 'SMB', storageAccountName: st!.outputs.name, accessMode: 'ReadWrite' }
      { name: 'neo4j-data', kind: 'SMB', storageAccountName: st!.outputs.name, accessMode: 'ReadWrite' }
    ]
  }
}

var agentIdentity = { userAssignedResourceIds: agentHosting ? [agentId.id] : [] }

// Secrets come from the agent Key Vault (scripts/agent-azure-secrets.sh writes them).
var neo4jSecrets = agentHosting
  ? [
      {
        name: 'neo4j-password'
        keyVaultUrl: '${kv.outputs.uri}secrets/neo4j-password'
        identity: agentId.id
      }
    ]
  : []

// What the agent reads on a PC from local/.env (scripts/local-env.sh), for the jobs.
var baseAgentEnv = agentHosting
  ? [
      { name: 'AZURE_CLIENT_ID', value: agentId!.properties.clientId }
      { name: 'AZURE_TENANT_ID', value: tenant().tenantId }
      { name: 'AZURE_SUBSCRIPTION_ID', value: subscription().subscriptionId }
      { name: 'OPSAGENT_FOUNDRY_ENDPOINT', value: 'https://${names.foundry}.openai.azure.com/' }
      { name: 'OPSAGENT_SERVICEBUS_NAMESPACE', value: '${names.sb}.servicebus.windows.net' }
      { name: 'OPSAGENT_SERVICEBUS_QUEUE', value: 'agent-triggers' }
      { name: 'OPSAGENT_KEYVAULT_URI', value: kv.outputs.uri }
      { name: 'OPSAGENT_LOG_ANALYTICS_WORKSPACE_ID', value: law.outputs.logAnalyticsWorkspaceId }
      { name: 'OPSAGENT_REGION', value: location }
      { name: 'OPSAGENT_LOCATION', value: location }
      { name: 'OPSAGENT_OWNER', value: tags.owner }
      { name: 'OPSAGENT_COST_CENTER', value: tags.costCenter }
      { name: 'OPSAGENT_NEO4J_URI', value: 'bolt://${names.neo4j}:7687' }
      { name: 'OPSAGENT_NEO4J_USER', value: 'neo4j' }
      { name: 'OPSAGENT_NEO4J_PASSWORD', secretRef: 'neo4j-password' }
      { name: 'OPSAGENT_TRACING_BACKEND', value: 'none' }
      { name: 'OPSAGENT_GITHUB_APP_ID', value: githubAppId }
      { name: 'OPSAGENT_GITHUB_APP_INSTALLATION_ID', value: githubAppInstallationId }
      { name: 'OPSAGENT_GIT_NAME', value: 'opsagent-bot[bot]' }
      { name: 'OPSAGENT_GIT_EMAIL', value: 'opsagent-bot[bot]@users.noreply.github.com' }
      { name: 'OPSAGENT_STATE_DIR', value: '/state' }
      { name: 'OPSAGENT_BUDGET_MONTHLY_MODEL_COST', value: monthlyModelCost }
    ]
  : []

var stateEnv = withState
  ? [
      { name: 'OPSAGENT_STATE_BACKEND', value: 'cosmos' }
      { name: 'OPSAGENT_COSMOS_ENDPOINT', value: cosmos!.outputs.endpoint }
      { name: 'OPSAGENT_COSMOS_DATABASE', value: 'opsagent' }
      // A job that reaches an approval (prd redeploy, a delete) leaves it waiting for /approve.
      { name: 'OPSAGENT_PARK_APPROVALS', value: 'true' }
    ]
  : []
var agentEnv = concat(baseAgentEnv, stateEnv)

var stateVolume = [{ name: 'state', storageType: 'AzureFile', storageName: 'opsagent-state' }]
var stateMount = [{ volumeName: 'state', mountPath: '/state' }]

// One job per catalog entry with a cron, so the Bicep can't drift from jobs.yaml.
var catalog = loadYamlContent('../../agent-config/jobs.yaml').jobs
var cronJobs = filter(catalog, j => contains(j, 'cron'))
// Valid cron that fires only on 29 February (next 2028-02-29): how a Container Apps job is paused.
var pausedCron = '0 0 29 2 *'

module cronJob 'br/public:avm/res/app/job:0.7.2' = [
  for j in cronJobs: if (agentHosting) {
    name: 'job-${j.name}'
    params: {
      name: take('caj-opsagent-${j.name}', 32)
      location: location
      tags: union(allTags, { job: j.name })
      environmentResourceId: cae!.outputs.resourceId
      workloadProfileName: 'Consumption'
      managedIdentities: agentIdentity
      triggerType: 'Schedule'
      scheduleTriggerConfig: { cronExpression: jobsPaused ? pausedCron : j.cron, parallelism: 1, replicaCompletionCount: 1 }
      replicaTimeout: j.timeout_minutes * 60
      replicaRetryLimit: 0
      secrets: neo4jSecrets
      volumes: stateVolume
      containers: [
        {
          name: 'agent'
          image: agentImage
          args: ['jobs', 'run', j.name]
          env: agentEnv
          resources: { cpu: '1.0', memory: '2Gi' } // avm/res/app/job types cpu as a string
          volumeMounts: stateMount
        }
      ]
    }
  }
]

// Catalog entries with an event: one job drains the agent-triggers queue whenever it holds
// messages (`opsagent jobs serve --drain` starts the runs the events ask for).
module eventJob 'br/public:avm/res/app/job:0.7.2' = if (agentHosting) {
  params: {
    name: 'caj-opsagent-events'
    location: location
    tags: union(allTags, { job: 'events' })
    environmentResourceId: cae!.outputs.resourceId
    workloadProfileName: 'Consumption'
    managedIdentities: agentIdentity
    triggerType: 'Event'
    eventTriggerConfig: {
      parallelism: 1
      replicaCompletionCount: 1
      scale: {
        minExecutions: 0
        maxExecutions: 1
        pollingInterval: 60
        rules: [
          {
            name: 'agent-triggers'
            type: 'azure-servicebus'
            identity: agentHosting ? agentId.id : ''
            metadata: {
              namespace: names.sb
              queueName: 'agent-triggers'
              messageCount: jobsPaused ? '1000000' : '1'
            }
          }
        ]
      }
    }
    replicaTimeout: max(map(filter(catalog, j => contains(j, 'event')), j => j.timeout_minutes)) * 60 + 600
    replicaRetryLimit: 0
    secrets: neo4jSecrets
    volumes: stateVolume
    containers: [
      {
        name: 'agent'
        image: agentImage
        args: ['jobs', 'serve', '--drain']
        env: agentEnv
        resources: { cpu: '1.0', memory: '2Gi' } // avm/res/app/job types cpu as a string
        volumeMounts: stateMount
      }
    ]
  }
}

// One-off commands in Azure, started by hand (`az containerapp job start`): fill or rebuild
// the graph in ca-neo4j after it starts empty or loses its store.
module graphSyncJob 'br/public:avm/res/app/job:0.7.2' = if (agentHosting) {
  params: {
    name: 'caj-opsagent-graph-sync'
    location: location
    tags: union(allTags, { job: 'graph-sync' })
    environmentResourceId: cae!.outputs.resourceId
    workloadProfileName: 'Consumption'
    managedIdentities: agentIdentity
    triggerType: 'Manual'
    manualTriggerConfig: { parallelism: 1, replicaCompletionCount: 1 }
    replicaTimeout: 3600
    replicaRetryLimit: 0
    secrets: neo4jSecrets
    volumes: stateVolume
    containers: [
      {
        name: 'agent'
        image: agentImage
        args: ['graph', 'sync', '--full', '--migrate']
        env: agentEnv
        resources: { cpu: '1.0', memory: '2Gi' } // avm/res/app/job types cpu as a string
        volumeMounts: stateMount
      }
    ]
  }
}

// Neo4j CE: at most one replica, scaled to zero when no Bolt connection is open (decided
// 2026-12-19: an always-on replica cost ~0.9 CAD a day idle), reachable only inside the environment
// (internal TCP ingress, bolt://ca-neo4j:7687). Its store is on Azure Files, which Neo4j
// advises against, so the graph is treated as rebuildable (`opsagent graph sync --full`).
module neo4j 'br/public:avm/res/app/container-app:0.23.1' = if (agentHosting) {
  params: {
    name: names.neo4j
    location: location
    tags: allTags
    environmentResourceId: cae!.outputs.resourceId
    workloadProfileName: 'Consumption'
    managedIdentities: agentIdentity
    ingressExternal: false
    ingressTransport: 'tcp'
    ingressTargetPort: 7687
    exposedPort: 7687
    ingressAllowInsecure: false
    // A TCP rule wakes it on the first Bolt connection (cold start about a minute).
    scaleSettings: {
      minReplicas: 0
      maxReplicas: 1
      rules: [{ name: 'bolt-connections', tcp: { metadata: { concurrentConnections: '10' } } }]
    }
    secrets: agentHosting
      ? [
          {
            name: 'neo4j-auth'
            keyVaultUrl: '${kv.outputs.uri}secrets/neo4j-auth'
            identity: agentId.id
          }
        ]
      : []
    volumes: [
      {
        name: 'data'
        storageType: 'AzureFile'
        storageName: 'neo4j-data'
        // nobrl: SMB byte-range locks break Neo4j's store locks; uid/gid: the neo4j user.
        mountOptions: 'nobrl,uid=7474,gid=7474,dir_mode=0750,file_mode=0640'
      }
    ]
    containers: [
      {
        name: 'neo4j'
        image: neo4jImage
        env: [
          { name: 'NEO4J_AUTH', secretRef: 'neo4j-auth' }
          { name: 'NEO4J_server_memory_heap_initial__size', value: '256m' }
          { name: 'NEO4J_server_memory_heap_max__size', value: '512m' }
          { name: 'NEO4J_server_memory_pagecache_size', value: '128m' }
          { name: 'NEO4J_server_default__listen__address', value: '0.0.0.0' }
        ]
        resources: { cpu: json('0.5'), memory: '1Gi' }
        volumeMounts: [{ volumeName: 'data', mountPath: '/data' }]
        probes: [
          {
            type: 'Liveness'
            tcpSocket: { port: 7687 }
            initialDelaySeconds: 60
            periodSeconds: 30
          }
        ]
      }
    ]
  }
}

// ---------- GitHub webhook receiver (M10 slice 3b) ----------
// Scale to zero, so it costs nothing while no one comments. It only verifies the HMAC signature
// and sends a message to agent-triggers (id-opsagent is Data Owner on the queue); OPA decides
// later, in the command job, whether that login may give the command. Public ingress is
// needed because GitHub calls it from outside; unsigned calls get 401.
module hooks 'br/public:avm/res/app/container-app:0.23.1' = if (withHooks) {
  params: {
    name: names.hooks
    location: location
    tags: allTags
    environmentResourceId: cae!.outputs.resourceId
    workloadProfileName: 'Consumption'
    managedIdentities: agentIdentity
    ingressExternal: true
    ingressTargetPort: 8000
    ingressAllowInsecure: false
    scaleSettings: {
      minReplicas: 0
      maxReplicas: 1
      rules: [{ name: 'http', http: { metadata: { concurrentRequests: '20' } } }]
    }
    secrets: [
      {
        name: 'github-webhook-secret'
        keyVaultUrl: '${kv.outputs.uri}secrets/github-webhook-secret'
        identity: agentId.id
      }
    ]
    containers: [
      {
        name: 'hooks'
        image: hooksImage
        env: [
          { name: 'AZURE_CLIENT_ID', value: agentId!.properties.clientId }
          { name: 'OPSAGENT_SERVICEBUS_NAMESPACE', value: '${names.sb}.servicebus.windows.net' }
          { name: 'OPSAGENT_SERVICEBUS_QUEUE', value: 'agent-triggers' }
          { name: 'OPSAGENT_GITHUB_WEBHOOK_SECRET', secretRef: 'github-webhook-secret' }
        ]
        resources: { cpu: json('0.25'), memory: '0.5Gi' }
        probes: [{ type: 'Liveness', httpGet: { path: '/healthz', port: 8000 } }]
      }
    ]
  }
}

// ---------- Durable run state (M10 slice 1) ----------

// Serverless: billed per request unit and GB, no fixed monthly cost. Entra-only data access
// (local auth off), so the agent can read and write items but not create containers: every
// container the code uses is declared here, with the partition key it expects
// (opsagent_agent.state; checkpoints and store follow langchain-azure-cosmosdb). Public
// network access like Service Bus and the state share: the Consumption jobs have no VNet,
// and the PC writes the pause flag too.
module cosmos 'br/public:avm/res/document-db/database-account:0.21.2' = if (withState) {
  params: {
    name: names.cosmos
    location: location
    tags: allTags
    capacityMode: 'Serverless'
    disableLocalAuthentication: true
    disableKeyBasedMetadataWriteAccess: true
    zoneRedundant: false
    enableAutomaticFailover: false
    backupPolicyType: 'Continuous'
    backupPolicyContinuousTier: 'Continuous7Days' // free; 30 days is billed
    minimumTlsVersion: 'Tls12'
    networkRestrictions: { publicNetworkAccess: 'Enabled', ipRules: [], virtualNetworkRules: [] }
    sqlDatabases: [
      {
        name: 'opsagent'
        containers: [
          { name: 'threads', paths: ['/id'] }
          { name: 'runs', paths: ['/id'], defaultTtl: 7776000 } // run records: 90 days
          { name: 'control', paths: ['/id'] }
          { name: 'wakeups', paths: ['/id'], defaultTtl: 1209600 } // wakeups the agent set: 14 days
          { name: 'goals', paths: ['/id'], defaultTtl: 31536000 } // goal measurements and state: 1 year
          { name: 'lessons', paths: ['/id'] } // lessons and reflection markers; no TTL, the dream job retires them
          { name: 'checkpoints', paths: ['/partition_key'] }
          { name: 'store', paths: ['/prefix'] }
        ]
      }
    ]
    sqlRoleAssignments: concat(
      [{ roleDefinitionId: 'Cosmos DB Built-in Data Contributor', principalId: agentId!.properties.principalId }],
      map(cosmosDataPrincipalIds, id => { roleDefinitionId: 'Cosmos DB Built-in Data Contributor', principalId: id })
    )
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
output webhookUrl string = withHooks ? 'https://${hooks!.outputs.fqdn}/webhooks/github' : ''
output cosmosEndpoint string = withState ? cosmos!.outputs.endpoint : ''
output agentJobs array = agentHosting ? map(cronJobs, j => take('caj-opsagent-${j.name}', 32)) : []
