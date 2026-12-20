// Workload reference template: pilot's main.bicep as it ran until 2026-12-20, kept when pilot,
// refdata and docjobs were removed (their full folders, app code included, are on the tag
// workloads-archive-2026-12). Nothing deploys this file: the build-from-design and
// vend-workload-lz skills copy its structure, and scripts/check-bicep.sh keeps it compiling
// and passing the template rules.
//
// Shape: an HTTP API on Container Apps with a PostgreSQL database (dev only) and a Key Vault,
// Log Analytics, and an Azure Monitor health model. One resource-group Deployment Stack per
// environment, stk-<workload>-<env> in rg-<workload>-<env>, deployed by deploy-workloads as
// id-deploy-<workload>-<env> (Contributor on that group only). The app identity
// id-<workload>-<env> and its roles come from vending, so the template assigns no roles.
//
// Lean for the POC: no VNet or private endpoints. Key Vault and PostgreSQL use public
// endpoints with Entra ID auth only, and the app scales to zero.
targetScope = 'resourceGroup'

metadata name = 'Workload reference template'
metadata description = 'API on Container Apps with PostgreSQL (Entra only), Key Vault and a health model.'

// ---------- Parameters ----------

@description('Workload name, used in resource names and the workload tag.')
@maxLength(8)
param workloadName string

@description('dev, test or prd. sandbox is used only by the agent\'s verification runs (FR-13).')
@allowed(['dev', 'test', 'prd', 'sandbox'])
param environmentName string

@description('Verification run ID. Set by sandbox_deploy in rg-sandbox, so runs never share names.')
param runId string = ''

param location string = resourceGroup().location

@description('Container image for the API. A workload with its own app/ uses ghcr.io/<owner>/<workload>-api:<app/VERSION>, built by deploy-workloads.')
param apiImage string = 'mcr.microsoft.com/k8se/quickstart:latest'

@description('Port the API container listens on.')
param apiPort int = 8080

@description('Liveness path, used by the Container Apps probes and the post-deploy smoke test.')
param apiHealthPath string = '/healthz'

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

@description('5xx responses in 5 minutes that turn the health model\'s API entity Unhealthy.')
@minValue(1)
param apiErrorThreshold int = 5

@description('Azure Monitor health model hm-<workload>-<env> (M7). Needs the vended identity id-<workload>-<env>-health (Reader on the group); in the sandbox the run creates its own, which needs Reader on the agent\'s sandbox delegable list (bootstrap). About 0.30 USD a month per metric signal; Resource Health signals are free.')
param healthModelEnabled bool = true

@description('Deploy the health model in sandbox runs too (the agent grants its sandbox identity Reader in rg-sandbox; bootstrap re-run 2026-12-12).')
param healthModelInSandbox bool = true

@description('Required tags. workload and environment are added from the parameters.')
param tags object

// ---------- Names ----------

// A sandbox run deploys the same template into the shared rg-sandbox, so every name carries
// the run ('sbx' + 4 characters) and the run creates its own app identity.
var isSandbox = environmentName == 'sandbox'
var envKey = isSandbox ? 'sbx${take(uniqueString(runId), 4)}' : environmentName
var allTags = union(tags, { workload: workloadName, environment: environmentName }, isSandbox ? { runId: runId } : {})
// Unchanged for dev, test and prd: their names must not move.
var suffix = take(isSandbox ? uniqueString(resourceGroup().id, runId) : uniqueString(resourceGroup().id), 6)
var names = {
  law: 'log-${workloadName}-${envKey}'
  id: 'id-${workloadName}-${envKey}'
  kv: take('kv-${workloadName}-${envKey}-${suffix}', 24) // sandbox: 24 exactly
  pg: 'psql-${workloadName}-${envKey}-${suffix}'
  db: 'app'
  cae: 'cae-${workloadName}-${envKey}'
  app: isSandbox ? 'ca-${workloadName}-${envKey}' : 'ca-${workloadName}-api'
  hm: 'hm-${workloadName}-${envKey}'
  healthId: 'id-${workloadName}-${envKey}-health'
}

// ---------- Identity (created by vending outside this stack; by the run in the sandbox) ----------

resource vendedId 'Microsoft.ManagedIdentity/userAssignedIdentities@2024-11-30' existing = if (!isSandbox) {
  name: names.id
}

module sandboxId 'br/public:avm/res/managed-identity/user-assigned-identity:0.6.0' = if (isSandbox) {
  params: {
    name: names.id
    location: location
    tags: allTags
  }
}

var app = {
  id: isSandbox ? sandboxId!.outputs.resourceId : vendedId.id
  principalId: isSandbox ? sandboxId!.outputs.principalId : vendedId!.properties.principalId
  clientId: isSandbox ? sandboxId!.outputs.clientId : vendedId!.properties.clientId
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
    // Sandbox vaults are deleted after an hour; purge protection would keep each one for 7 days.
    enablePurgeProtection: !isSandbox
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
    // db-schedule stops the dev server nights and weekends (deploy-rg-stack starts it first).
    tags: environmentName == 'dev' ? union(allTags, { autoStop: 'true' }) : allTags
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
        objectId: app.principalId
        principalName: names.id
        principalType: 'ServicePrincipal'
      }
    ]
    // Public endpoint (exception: no private endpoints in the POC) with the "Allow Azure
    // services" rule (0.0.0.0); Entra ID only auth is the access control. The AVM module defaults
    // publicNetworkAccess to Disabled, which made any firewall rule moot (e2e alert scenario,
    // 2026-12-09). One rule per app outbound IP (PR 56) was tried and dropped 2026-12-13: a
    // Consumption environment has ~160 egress IPs from the region's shared pool, so the rules
    // barely narrowed access and the server wrote them ~a batch a minute (12 of 16 min per
    // deploy). Tighter later: VNet-integrated environment + PostgreSQL private access.
    publicNetworkAccess: 'Enabled'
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
  }
}

// Public endpoint host name of the server; same value as pg's fqdn output.
var pgHost = '${names.pg}.postgres.database.azure.com'

module api 'br/public:avm/res/app/container-app:0.23.1' = {
  params: {
    name: names.app
    location: location
    tags: allTags
    environmentResourceId: cae.outputs.resourceId
    workloadProfileName: 'Consumption'
    managedIdentities: { userAssignedResourceIds: [app.id] }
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
          { name: 'AZURE_CLIENT_ID', value: app.clientId }
          // Built from the name, not pg's output, so the app and the server deploy in parallel.
          { name: 'PGHOST', value: databaseEnabled ? pgHost : '' }
          { name: 'PGDATABASE', value: names.db }
          { name: 'PGUSER', value: names.id }
          { name: 'KEY_VAULT_URI', value: kv.outputs.uri }
          { name: 'APP_ENVIRONMENT', value: environmentName }
        ]
        // Both probes use the liveness path: /readyz checks Key Vault and PostgreSQL, and a
        // dependency outage should not take the app out of rotation or restart it.
        probes: [
          {
            type: 'Liveness'
            httpGet: { path: apiHealthPath, port: apiPort }
            initialDelaySeconds: 5
            periodSeconds: 30
            failureThreshold: 3
          }
          {
            type: 'Readiness'
            httpGet: { path: apiHealthPath, port: apiPort }
            initialDelaySeconds: 3
            periodSeconds: 10
          }
        ]
      }
    ]
  }
}

// ---------- Outputs (read by the post-deploy check) ----------

// ---------- Alerts ----------

// No resource-level metric alert: the health model's root alerts (below) replaced the API 5xx
// alert once the live e2e saw the model turn Unhealthy and its alert fire (2026-12-13).
// Ops Agent finds fired alerts in Resource Graph with `opsagent jobs run alert-triage`.

// ---------- Health model (M7) ----------

var deployHealthModel = healthModelEnabled && (!isSandbox || healthModelInSandbox)

resource vendedHealthId 'Microsoft.ManagedIdentity/userAssignedIdentities@2024-11-30' existing = if (deployHealthModel && !isSandbox) {
  name: names.healthId
}

module sandboxHealthId 'br/public:avm/res/managed-identity/user-assigned-identity:0.6.0' = if (deployHealthModel && isSandbox) {
  params: {
    name: names.healthId
    location: location
    tags: allTags
  }
}

module sandboxHealthReader 'br/public:avm/res/authorization/role-assignment/rg-scope:0.1.1' = if (deployHealthModel && isSandbox) {
  params: {
    principalId: sandboxHealthId!.outputs.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionIdOrName: 'acdd72a7-3385-48ef-bd42-f606fba81ae7' // Reader
    description: '${workloadName} sandbox health model identity'
  }
}

// Root -> API -> Key Vault, PostgreSQL. No entity for the Container Apps environment:
// Resource Health doesn't cover Container Apps (422) and it has no metric, so it stayed
// Unknown (2026-12-13). Metric signals: 2 on the
// API, 1 on PostgreSQL (dev only), so 3 in dev and 2 in test and prd. Key Vault and the
// database are Limited: the API keeps serving /healthz without them, and db-schedule stops
// the dev database every night, which must not page anyone.
var apiSignals = [
  {
    name: 'api-5xx'
    displayName: 'API 5xx responses (5 min)'
    metricNamespace: 'Microsoft.App/containerApps'
    metricName: 'Requests'
    aggregationType: 'Total'
    dimensionFilter: 'statusCodeCategory eq \'5xx\''
    dataUnit: 'Count'
    degraded: { operator: 'GreaterThan', threshold: 0 }
    unhealthy: { operator: 'GreaterThan', threshold: apiErrorThreshold }
  }
  {
    name: 'api-restarts'
    displayName: 'API container restarts (5 min)'
    metricNamespace: 'Microsoft.App/containerApps'
    metricName: 'RestartCount'
    aggregationType: 'Total'
    dataUnit: 'Count'
    degraded: { operator: 'GreaterThan', threshold: 0 }
    unhealthy: { operator: 'GreaterThan', threshold: 2 }
  }
]
// Resource IDs from names, not module outputs, so `bicep snapshot` (the conformance check's
// signal count) can evaluate the entities.
var healthEntities = concat(
  [
    {
      name: 'api'
      displayName: 'API (${names.app})'
      resourceId: resourceId('Microsoft.App/containerApps', names.app)
      signals: apiSignals
    }
    {
      name: 'key-vault'
      displayName: 'Key Vault'
      parent: 'api'
      resourceId: resourceId('Microsoft.KeyVault/vaults', names.kv)
      impact: 'Limited'
    }
  ],
  databaseEnabled
    ? [
        {
          name: 'database'
          displayName: 'PostgreSQL'
          parent: 'api'
          resourceId: resourceId('Microsoft.DBforPostgreSQL/flexibleServers', names.pg)
          impact: 'Limited'
          signals: [
            {
              name: 'db-alive'
              displayName: 'Database alive'
              metricNamespace: 'Microsoft.DBforPostgreSQL/flexibleServers'
              metricName: 'is_db_alive'
              aggregationType: 'Minimum'
              dataUnit: 'Count'
              unhealthy: { operator: 'LessThan', threshold: 1 }
            }
          ]
        }
      ]
    : []
)

// In workloads/<name>/main.bicep this path is '../../infra/modules/health-model.bicep'.
module healthModel '../../modules/health-model.bicep' = if (deployHealthModel) {
  // After the resources it watches, so the first evaluation finds them.
  dependsOn: [api, kv, pg]
  params: {
    name: names.hm
    location: location
    tags: allTags
    rootDisplayName: '${workloadName} ${environmentName}'
    identityResourceId: isSandbox ? sandboxHealthId!.outputs.resourceId : vendedHealthId.id
    entities: healthEntities
    unhealthyAlertSeverity: isSandbox ? '' : 'Sev1'
    // dev has no Degraded alert: the nightly database stop degrades it on purpose.
    degradedAlertSeverity: (isSandbox || environmentName == 'dev') ? '' : 'Sev3'
  }
}

output apiUrl string = 'https://${api.outputs.fqdn}'
output healthUrl string = 'https://${api.outputs.fqdn}${apiHealthPath}'
@description('Readiness (Key Vault and PostgreSQL as the app identity). The post-deploy check needs 200 here.')
output readyUrl string = 'https://${api.outputs.fqdn}/readyz'
output keyVaultUri string = kv.outputs.uri
output databaseFqdn string = databaseEnabled ? (pg!.outputs.?fqdn ?? '') : ''
output appIdentityClientId string = app.clientId
@description('Health model and root entity, read by health_state and the post-deploy check. Empty when off.')
output healthModelName string = deployHealthModel ? names.hm : ''
