targetScope = 'resourceGroup'

metadata name = 'Reference data workload (refdata)'
metadata description = 'Internal reference-data API on Container Apps with Log Analytics and alerts.'

@description('Workload name, used in resource names and the workload tag.')
@maxLength(8)
param workloadName string

@description('dev, test or prd. sandbox is used only by the agent\'s verification runs (FR-13).')
@allowed([
  'dev'
  'test'
  'prd'
  'sandbox'
])
param environmentName string

@description('Verification run ID. Set by sandbox_deploy in rg-sandbox, so runs never share names.')
param runId string = ''

param location string = resourceGroup().location

@description('Container image for the API (workloads/refdata/app, built by deploy-workloads). The tag is app/VERSION.')
param apiImage string = 'ghcr.io/hosseinnassiri/refdata-api:${trim(loadTextContent('app/VERSION'))}'

@description('Port the API container listens on.')
param apiPort int = 8080

@description('Log Analytics workspace SKU from the approved design.')
param logSkuName string

@description('Container Apps environment workload profile from the approved design.')
param environmentSkuName string

@description('Container App SKU description from the approved design.')
param apiSku string

@description('Log Analytics daily ingestion cap in GB.')
param logDailyQuotaGb string = '0.05'

@description('Azure Monitor alert rules for the feedback loop (M5). Off in the sandbox.')
param alertsEnabled bool = true

@description('5xx responses in 5 minutes that fire the API error alert.')
@minValue(1)
param apiErrorThreshold int = 5

@description('Replica restarts in 15 minutes that fire the API restart alert.')
@minValue(1)
param replicaRestartThreshold int = 3

@description('Azure Monitor health model hm-<workload>-<env> (M7), read by the vended identity id-<workload>-<env>-health (Reader on the group). About 0.30 USD a month per metric signal; Resource Health signals are free.')
param healthModelEnabled bool = true

@description('Deploy the health model in sandbox runs too (the run creates its own identity and gives it Reader in rg-sandbox).')
param healthModelInSandbox bool = true

@description('Application (client) ID of the API\'s Entra app registration (scripts/register-api-app.sh). Callers send a bearer token for api://<id>. Empty: sign-in is still on and every request gets 401, until the registration exists.')
param authClientId string = ''

@description('Custom domain for the API, such as refdata.duckdns.org. Empty means none. Before setting it, the domain\'s DNS needs an A record to the environment\'s IP (output environmentIp) and a TXT record at asuid.<domain> with output domainVerificationId. The free managed certificate is validated over HTTP, so no CNAME is needed (DuckDNS has none). Ignored in sandbox runs.')
param customDomainName string = ''

@description('Serve the custom domain over HTTPS with its managed certificate. Leave false on the first deploy with a new customDomainName: that deploy adds the hostname and issues the certificate, which needs the hostname on the app first. Set true afterwards.')
param customDomainBound bool = false

@description('Required tags. workload and environment are added from the parameters.')
param tags object

var isSandbox = environmentName == 'sandbox'
var envKey = isSandbox ? 'sbx${take(uniqueString(runId), 4)}' : environmentName
var allTags = union(
  {
    managedBy: 'bicep'
  },
  tags,
  {
    workload: workloadName
    environment: environmentName
  },
  isSandbox
    ? {
        runId: runId
      }
    : {}
)
var suffix = take(isSandbox ? uniqueString(resourceGroup().id, runId) : uniqueString(resourceGroup().id), 6)
var names = {
  law: 'log-${workloadName}-${envKey}'
  id: 'id-${workloadName}-${envKey}'
  cae: 'cae-${workloadName}-${envKey}'
  app: isSandbox ? 'ca-${workloadName}-${envKey}' : 'ca-${workloadName}-api'
  auth: 'auth-${workloadName}-${envKey}-${suffix}'
  hm: 'hm-${workloadName}-${envKey}'
  healthId: 'id-${workloadName}-${envKey}-health'
  cert: 'mc-${workloadName}-${envKey}-api'
}

var useCustomDomain = !empty(customDomainName) && !isSandbox
// By ID, not a symbolic reference: the certificate depends on the app (the hostname has to be
// on the app before Azure issues it), so a reference back would be a cycle.
var certificateId = resourceId('Microsoft.App/managedEnvironments/managedCertificates', names.cae, names.cert)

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

var appIdentity = {
  id: isSandbox ? sandboxId!.outputs.resourceId : vendedId.id
  clientId: isSandbox ? sandboxId!.outputs.clientId : vendedId!.properties.clientId
}

module law 'br/public:avm/res/operational-insights/workspace:0.16.2' = {
  params: {
    name: names.law
    location: location
    tags: allTags
    skuName: logSkuName
    dataRetention: 30
    dailyQuotaGb: logDailyQuotaGb
  }
}

module cae 'br/public:avm/res/app/managed-environment:0.17.1' = {
  params: {
    name: names.cae
    location: location
    tags: allTags
    zoneRedundant: false
    // The AVM module defaults to Disabled, which turns away all internet traffic (403 "public
    // network access on this managed environment is disabled"). The API is public behind Entra
    // sign-in, and the managed certificate is validated over HTTP from the internet.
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
    workloadProfiles: [
      {
        name: environmentSkuName
        workloadProfileType: environmentSkuName
      }
    ]
  }
}

module api 'br/public:avm/res/app/container-app:0.23.1' = {
  params: {
    name: names.app
    location: location
    tags: allTags
    environmentResourceId: cae.outputs.resourceId
    workloadProfileName: environmentSkuName
    managedIdentities: {
      userAssignedResourceIds: [appIdentity.id]
    }
    ingressExternal: true
    ingressTargetPort: apiPort
    ingressAllowInsecure: false
    // Entra ID sign-in (Easy Auth): no anonymous calls. The API takes bearer tokens for its app
    // registration, so no client secret is needed. Probes go to the container directly.
    authConfig: {
      platform: {
        enabled: true
      }
      globalValidation: {
        unauthenticatedClientAction: 'Return401'
      }
      identityProviders: {
        azureActiveDirectory: empty(authClientId)
          ? {}
          : {
              enabled: true
              registration: {
                clientId: authClientId
                openIdIssuer: '${environment().authentication.loginEndpoint}${tenant().tenantId}/v2.0'
              }
              validation: {
                allowedAudiences: [
                  'api://${authClientId}'
                  authClientId
                ]
              }
            }
      }
    }
    customDomains: useCustomDomain
      ? [
          {
            name: customDomainName
            bindingType: customDomainBound ? 'SniEnabled' : 'Disabled'
            certificateId: customDomainBound ? certificateId : null
          }
        ]
      : []
    scaleSettings: {
      minReplicas: 0
      maxReplicas: 1
      rules: [
        {
          name: 'http'
          http: {
            metadata: {
              concurrentRequests: '50'
            }
          }
        }
      ]
    }
    containers: [
      {
        name: 'api'
        image: apiImage
        resources: {
          cpu: json('0.25')
          memory: '0.5Gi'
        }
        env: [
          {
            name: 'AZURE_CLIENT_ID'
            value: appIdentity.clientId
          }
          {
            name: 'APP_ENVIRONMENT'
            value: environmentName
          }
          {
            name: 'API_SKU'
            value: apiSku
          }
        ]
        probes: [
          {
            type: 'Liveness'
            httpGet: {
              path: '/healthz'
              port: apiPort
            }
            initialDelaySeconds: 5
            periodSeconds: 30
            failureThreshold: 3
          }
          {
            type: 'Readiness'
            httpGet: {
              path: '/healthz'
              port: apiPort
            }
            initialDelaySeconds: 3
            periodSeconds: 10
          }
        ]
      }
    ]
  }
}

// Free managed certificate for the custom domain (DigiCert, renewed by Azure). HTTP validation:
// the domain's A record points at the environment and the app must stay reachable from the
// internet, which scale-to-zero allows (a request wakes it).
resource caeExisting 'Microsoft.App/managedEnvironments@2025-01-01' existing = {
  name: names.cae
}

resource apiCertificate 'Microsoft.App/managedEnvironments/managedCertificates@2025-01-01' = if (useCustomDomain) {
  parent: caeExisting
  name: names.cert
  location: location
  tags: allTags
  dependsOn: [api]
  properties: {
    subjectName: customDomainName
    domainControlValidation: 'HTTP'
  }
}

module apiErrors 'br/public:avm/res/insights/metric-alert:0.4.1' = if (alertsEnabled && !isSandbox) {
  params: {
    name: 'alert-${workloadName}-${envKey}-api-5xx'
    alertDescription: 'The ${workloadName} API returned more than ${apiErrorThreshold} 5xx responses in 5 minutes.'
    severity: 2
    evaluationFrequency: 'PT1M'
    windowSize: 'PT5M'
    scopes: [
      api.outputs.resourceId
    ]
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
          dimensions: [
            {
              name: 'statusCodeCategory'
              operator: 'Include'
              values: [
                '5xx'
              ]
            }
          ]
          operator: 'GreaterThan'
          threshold: apiErrorThreshold
          timeAggregation: 'Total'
        }
      ]
    }
  }
}

module apiReplicaRestarts 'br/public:avm/res/insights/metric-alert:0.4.1' = if (alertsEnabled && !isSandbox) {
  params: {
    name: 'alert-${workloadName}-${envKey}-api-restarts'
    alertDescription: 'The ${workloadName} API replica restarts exceeded the threshold in 15 minutes.'
    severity: 2
    evaluationFrequency: 'PT5M'
    windowSize: 'PT15M'
    scopes: [
      api.outputs.resourceId
    ]
    targetResourceType: 'Microsoft.App/containerApps'
    targetResourceRegion: location
    tags: allTags
    criteria: {
      'odata.type': 'Microsoft.Azure.Monitor.SingleResourceMultipleMetricCriteria'
      allof: [
        {
          criterionType: 'StaticThresholdCriterion'
          name: 'api-restarts'
          metricNamespace: 'Microsoft.App/containerApps'
          metricName: 'RestartCount'
          operator: 'GreaterThan'
          threshold: replicaRestartThreshold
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

// Root -> api -> log. Metric signals are the api's two design alerts (5xx, restarts): 2 per
// environment. No entity for the Container Apps environment: Resource Health doesn't cover
// Container Apps (422) and it has no metric, so it would stay Unknown (2026-12-13). The
// workspace is Limited: the API serves without it. Resource IDs from names, so
// `bicep snapshot` can count the signals.
var healthEntities = [
  {
    name: 'api'
    displayName: 'API (${names.app})'
    resourceId: resourceId('Microsoft.App/containerApps', names.app)
    signals: [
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
        displayName: 'API replica restarts (5 min)'
        metricNamespace: 'Microsoft.App/containerApps'
        metricName: 'RestartCount'
        aggregationType: 'Total'
        dataUnit: 'Count'
        degraded: { operator: 'GreaterThan', threshold: 0 }
        unhealthy: { operator: 'GreaterThan', threshold: replicaRestartThreshold }
      }
    ]
  }
  {
    name: 'log'
    displayName: 'Log Analytics workspace'
    parent: 'api'
    resourceId: resourceId('Microsoft.OperationalInsights/workspaces', names.law)
    impact: 'Limited'
  }
]

module healthModel '../../infra/modules/health-model.bicep' = if (deployHealthModel) {
  // After the resources it watches, so the first evaluation finds them.
  dependsOn: [api, law]
  params: {
    name: names.hm
    location: location
    tags: allTags
    rootDisplayName: '${workloadName} ${environmentName}'
    identityResourceId: isSandbox ? sandboxHealthId!.outputs.resourceId : vendedHealthId.id
    entities: healthEntities
    unhealthyAlertSeverity: isSandbox ? '' : 'Sev1'
    degradedAlertSeverity: (isSandbox || environmentName == 'dev') ? '' : 'Sev3'
  }
}

output apiUrl string = 'https://${api.outputs.fqdn}'
@description('Custom domain URL, empty when none or not bound yet.')
output customDomainUrl string = useCustomDomain && customDomainBound ? 'https://${customDomainName}/' : ''
@description('IP address for the custom domain\'s A record.')
output environmentIp string = cae.outputs.?staticIp ?? ''
@description('Value for the custom domain\'s TXT record at asuid.<domain>.')
output domainVerificationId string = cae.outputs.domainVerificationId
output healthUrl string = 'https://${api.outputs.fqdn}/'
@description('Health model and root entity, read by health_state and the post-deploy check. Empty when off.')
output healthModelName string = deployHealthModel ? names.hm : ''
