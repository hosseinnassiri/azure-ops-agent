// Reference workload "pilot": an HTTP API on Container Apps (app/, a small FastAPI service
// with /healthz, /readyz and /version) with a PostgreSQL database and a Key Vault. It stands in for a typical app-team workload so the agent can learn the estate,
// find drift, and ship changes through dev, test and prd.
//
// One resource-group Deployment Stack per environment: stk-pilot-<env> in rg-pilot-<env>,
// deployed by deploy-pilot as id-deploy-pilot-<env> (Contributor on that group only).
// The app identity id-pilot-<env> and its Key Vault role are created outside the stack by
// vending (infra/bootstrap for now), so this template needs no role assignment rights.
//
// Lean for the POC (Visual Studio credit): no VNet or private endpoints. Key Vault and SQL use
// public endpoints with Entra ID auth only (exception in policies/data/exceptions.yaml), SQL
// uses the free offer (pauses when the monthly free limit is used), and the app scales to zero.
targetScope = 'resourceGroup'

metadata name = 'Reference workload (pilot)'
metadata description = 'API on Container Apps with Azure SQL (Entra only) and Key Vault.'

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

@description('Container image for the API. Default: the pilot API in app/, built and pushed to GHCR by deploy-pilot, tagged with app/VERSION.')
param apiImage string = 'ghcr.io/hosseinnassiri/pilot-api:${trim(loadTextContent('app/VERSION'))}'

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

@description('Azure Monitor alert rules for the feedback loop (M5): Ops Agent polls fired alerts and triages them. Off in the sandbox. About 0.10 USD a month per rule.')
param alertsEnabled bool = true

@description('5xx responses in 5 minutes that fire the API error alert.')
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
  // After the app, so its outbound IPs exist for the firewall.
  dependsOn: [api]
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
        objectId: app.principalId
        principalName: names.id
        principalType: 'ServicePrincipal'
      }
    ]
    // Public endpoint (exception: no private endpoints in the POC), open only to the pilot
    // app's outbound IPs, read from the deployed Container App. The AVM module defaults
    // publicNetworkAccess to Disabled, which made any firewall rule moot: the app's connections
    // timed out and /readyz was never ready (found by the e2e alert scenario, 2026-12-09).
    // Consumption egress IPs can change; the 5xx alert catches it, a redeploy picks up the new set.
    publicNetworkAccess: 'Enabled'
    firewallRules: map(apiApp.properties.outboundIpAddresses, (ip, i) => {
      name: 'pilot-api-outbound-${i}'
      startIpAddress: ip
      endIpAddress: ip
    })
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
          // Built from the name, not pg's output: the server is deployed after the app (firewall).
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

resource apiApp 'Microsoft.App/containerApps@2025-07-01' existing = {
  name: names.app
}

// ---------- Outputs (read by the post-deploy check) ----------

// ---------- Alerts (M5 feedback loop) ----------

// No action group: Ops Agent finds fired alerts in Resource Graph (alertsmanagementresources)
// with `opsagent jobs run alert-triage`, so they wait there while the agent is off.
module apiErrors 'br/public:avm/res/insights/metric-alert:0.4.1' = if (alertsEnabled && !isSandbox) {
  params: {
    name: 'alert-${workloadName}-${envKey}-api-5xx'
    alertDescription: 'The ${workloadName} API returned more than ${apiErrorThreshold} 5xx responses in 5 minutes.'
    severity: 2
    evaluationFrequency: 'PT1M'
    windowSize: 'PT5M'
    scopes: [api.outputs.resourceId]
    targetResourceType: 'Microsoft.App/containerApps'
    targetResourceRegion: location
    tags: allTags
    criteria: {
      'odata.type': 'Microsoft.Azure.Monitor.SingleResourceMultipleMetricCriteria'
      allof: [
        {
          criterionType: 'StaticThresholdCriterion'
          name: 'api-5xx'
          metricNamespace: 'Microsoft.App/containerApps'
          metricName: 'Requests'
          dimensions: [{ name: 'statusCodeCategory', operator: 'Include', values: ['5xx'] }]
          operator: 'GreaterThan'
          threshold: apiErrorThreshold
          timeAggregation: 'Total'
        }
      ]
    }
  }
}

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

// Root -> API -> Key Vault, Container Apps environment, PostgreSQL. Metric signals: 2 on the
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
      name: 'environment'
      displayName: 'Container Apps environment'
      parent: 'api'
      resourceId: resourceId('Microsoft.App/managedEnvironments', names.cae)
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

module healthModel '../../infra/modules/health-model.bicep' = if (deployHealthModel) {
  // After the resources it watches, so the first evaluation finds them.
  dependsOn: [api, kv, cae, pg]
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
    // The API needs an action group on each alert (ArrayLengthShort, 2026-12-12). ag-opsagent
    // (governance) forwards to the agent; the alert processing rule adds the same group, and
    // Azure calls a group once per alert.
    actionGroupIds: isSandbox
      ? []
      : [resourceId(subscription().subscriptionId, 'rg-opsagent', 'Microsoft.Insights/actionGroups', 'ag-opsagent')]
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
