targetScope = 'resourceGroup'

metadata name = 'Document intake API with queued background processing'
metadata description = 'Container Apps API and worker with Service Bus queue, diagnostics, alerts and health model.'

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

@description('Placeholder image for the API until app code exists.')
param apiImage string = 'mcr.microsoft.com/k8se/quickstart:latest'

@description('Placeholder image for the worker until app code exists.')
param workerImage string = 'mcr.microsoft.com/k8se/quickstart:latest'

@description('Port the API and worker containers listen on.')
param containerPort int = 80

@description('Log Analytics workspace SKU from the approved design.')
param logSkuName string

@description('Container Apps environment workload profile from the approved design.')
param environmentSkuName string

@description('Service Bus namespace SKU from the approved design.')
param serviceBusSkuName string

@description('Container App SKU description from the approved design.')
param apiSku string

@description('Container App SKU description from the approved design.')
param workerSku string

@description('Log Analytics daily ingestion cap in GB.')
param logDailyQuotaGb string = '0.05'

@description('Azure Monitor alert rules for the feedback loop (M5). Off in the sandbox.')
param alertsEnabled bool = true

@description('Active queue messages in 15 minutes that fire the backlog alert.')
@minValue(1)
param queueActiveMessagesThreshold int = 5

@description('Dead-letter messages in 15 minutes that fire the dead-letter alert.')
@minValue(0)
param queueDeadletterThreshold int = 0

@description('API 5xx responses in 5 minutes that fire the API error alert.')
@minValue(1)
param apiErrorThreshold int = 5

@description('Replica restarts in 15 minutes that fire the restart alerts.')
@minValue(1)
param replicaRestartThreshold int = 3

@description('Azure Monitor health model hm-<workload>-<env> (M7), read by the vended identity id-<workload>-<env>-health (Reader on the group). About 0.30 USD a month per metric signal; Resource Health signals are free.')
param healthModelEnabled bool = true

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
  sb: 'sbns-${workloadName}-${envKey}-${suffix}'
  queue: 'document-jobs'
  api: isSandbox ? 'ca-${workloadName}-api-${envKey}' : 'ca-${workloadName}-api'
  worker: isSandbox ? 'ca-${workloadName}-worker-${envKey}' : 'ca-${workloadName}-worker'
  hm: 'hm-${workloadName}-${envKey}'
  healthId: 'id-${workloadName}-${envKey}-health'
}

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

module sb 'br/public:avm/res/service-bus/namespace:0.17.2' = {
  params: {
    name: names.sb
    location: location
    tags: allTags
    skuObject: {
      name: serviceBusSkuName
    }
    zoneRedundant: false
    disableLocalAuth: true
    publicNetworkAccess: 'Enabled'
    queues: [
      {
        name: names.queue
        maxDeliveryCount: 5
        defaultMessageTimeToLive: 'P7D'
        deadLetteringOnMessageExpiration: true
        lockDuration: 'PT5M'
      }
    ]
    diagnosticSettings: [
      {
        workspaceResourceId: law.outputs.resourceId
      }
    ]
  }
}

module api 'br/public:avm/res/app/container-app:0.23.1' = {
  params: {
    name: names.api
    location: location
    tags: allTags
    environmentResourceId: cae.outputs.resourceId
    workloadProfileName: environmentSkuName
    managedIdentities: {
      userAssignedResourceIds: [appIdentity.id]
    }
    ingressExternal: true
    ingressTargetPort: containerPort
    ingressAllowInsecure: false
    authConfig: {
      platform: {
        enabled: true
      }
      globalValidation: {
        unauthenticatedClientAction: 'Return401'
      }
      identityProviders: {
        azureActiveDirectory: {}
      }
    }
    runtime: {
      dotnet: {}
    }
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
            name: 'SERVICEBUS_NAMESPACE'
            value: '${names.sb}.servicebus.windows.net'
          }
          {
            name: 'SERVICEBUS_QUEUE'
            value: names.queue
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
              path: '/'
              port: containerPort
            }
            initialDelaySeconds: 5
            periodSeconds: 30
            failureThreshold: 3
          }
          {
            type: 'Readiness'
            httpGet: {
              path: '/'
              port: containerPort
            }
            initialDelaySeconds: 3
            periodSeconds: 10
          }
        ]
      }
    ]
  }
}

module worker 'br/public:avm/res/app/container-app:0.23.1' = {
  params: {
    name: names.worker
    location: location
    tags: allTags
    environmentResourceId: cae.outputs.resourceId
    workloadProfileName: environmentSkuName
    managedIdentities: {
      userAssignedResourceIds: [appIdentity.id]
    }
    disableIngress: true
    runtime: {
      dotnet: {}
    }
    scaleSettings: {
      minReplicas: 0
      maxReplicas: 1
      rules: [
        {
          name: 'queue'
          custom: {
            type: 'azure-servicebus'
            metadata: {
              namespace: names.sb
              queueName: names.queue
              messageCount: '5'
            }
            identity: appIdentity.id
          }
        }
      ]
    }
    containers: [
      {
        name: 'worker'
        image: workerImage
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
            name: 'SERVICEBUS_NAMESPACE'
            value: '${names.sb}.servicebus.windows.net'
          }
          {
            name: 'SERVICEBUS_QUEUE'
            value: names.queue
          }
          {
            name: 'WORKER_SKU'
            value: workerSku
          }
        ]
      }
    ]
  }
}

module sbActiveMessages 'br/public:avm/res/insights/metric-alert:0.4.1' = if (alertsEnabled && !isSandbox) {
  params: {
    name: 'alert-${workloadName}-${envKey}-sb-active-messages'
    alertDescription: 'The ${workloadName} Service Bus queue active messages exceeded the operating threshold in 15 minutes.'
    severity: 2
    evaluationFrequency: 'PT5M'
    windowSize: 'PT15M'
    scopes: [
      sb.outputs.resourceId
    ]
    targetResourceType: 'Microsoft.ServiceBus/namespaces'
    targetResourceRegion: location
    tags: allTags
    criteria: {
      'odata.type': 'Microsoft.Azure.Monitor.SingleResourceMultipleMetricCriteria'
      allof: [
        {
          criterionType: 'StaticThresholdCriterion'
          name: 'sb-active-messages'
          metricNamespace: 'Microsoft.ServiceBus/namespaces'
          metricName: 'ActiveMessages'
          dimensions: [
            {
              name: 'EntityName'
              operator: 'Include'
              values: [
                names.queue
              ]
            }
          ]
          operator: 'GreaterThan'
          threshold: queueActiveMessagesThreshold
          timeAggregation: 'Average'
        }
      ]
    }
  }
}

module sbDeadletterMessages 'br/public:avm/res/insights/metric-alert:0.4.1' = if (alertsEnabled && !isSandbox) {
  params: {
    name: 'alert-${workloadName}-${envKey}-sb-deadletter-messages'
    alertDescription: 'The ${workloadName} Service Bus queue dead-letter messages exceeded the operating threshold in 15 minutes.'
    severity: 2
    evaluationFrequency: 'PT5M'
    windowSize: 'PT15M'
    scopes: [
      sb.outputs.resourceId
    ]
    targetResourceType: 'Microsoft.ServiceBus/namespaces'
    targetResourceRegion: location
    tags: allTags
    criteria: {
      'odata.type': 'Microsoft.Azure.Monitor.SingleResourceMultipleMetricCriteria'
      allof: [
        {
          criterionType: 'StaticThresholdCriterion'
          name: 'sb-deadletter-messages'
          metricNamespace: 'Microsoft.ServiceBus/namespaces'
          metricName: 'DeadletteredMessages'
          dimensions: [
            {
              name: 'EntityName'
              operator: 'Include'
              values: [
                names.queue
              ]
            }
          ]
          operator: 'GreaterThan'
          threshold: queueDeadletterThreshold
          timeAggregation: 'Average'
        }
      ]
    }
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

module workerReplicaRestarts 'br/public:avm/res/insights/metric-alert:0.4.1' = if (alertsEnabled && !isSandbox) {
  params: {
    name: 'alert-${workloadName}-${envKey}-worker-restarts'
    alertDescription: 'The ${workloadName} worker replica restarts exceeded the threshold in 15 minutes.'
    severity: 2
    evaluationFrequency: 'PT5M'
    windowSize: 'PT15M'
    scopes: [
      worker.outputs.resourceId
    ]
    targetResourceType: 'Microsoft.App/containerApps'
    targetResourceRegion: location
    tags: allTags
    criteria: {
      'odata.type': 'Microsoft.Azure.Monitor.SingleResourceMultipleMetricCriteria'
      allof: [
        {
          criterionType: 'StaticThresholdCriterion'
          name: 'worker-restarts'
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

var deployHealthModel = healthModelEnabled && !isSandbox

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
    roleDefinitionIdOrName: 'acdd72a7-3385-48ef-bd42-f606fba81ae7'
    description: '${workloadName} sandbox health model identity'
  }
}

var healthEntities = [
  {
    name: 'api'
    displayName: 'API (${names.api})'
    resourceId: resourceId('Microsoft.App/containerApps', names.api)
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
        displayName: 'API replica restarts (15 min)'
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
    name: 'worker'
    displayName: 'Worker (${names.worker})'
    parent: 'api'
    resourceId: resourceId('Microsoft.App/containerApps', names.worker)
    signals: [
      {
        name: 'worker-restarts'
        displayName: 'Worker replica restarts (15 min)'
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
    name: 'servicebus' // health model entity names need 3+ characters
    displayName: 'Service Bus queue'
    parent: 'api'
    resourceId: resourceId('Microsoft.ServiceBus/namespaces', names.sb)
    signals: [
      {
        name: 'sb-active-messages'
        displayName: 'Queue active messages (15 min)'
        metricNamespace: 'Microsoft.ServiceBus/namespaces'
        metricName: 'ActiveMessages'
        aggregationType: 'Average'
        dataUnit: 'Count'
        dimensionFilter: 'EntityName eq \'${names.queue}\''
        unhealthy: { operator: 'GreaterThan', threshold: queueActiveMessagesThreshold }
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
  dependsOn: [
    api
    worker
    sb
    law
  ]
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
output healthUrl string = 'https://${api.outputs.fqdn}/'
@description('Health model and root entity, read by health_state and the post-deploy check. Empty when off.')
output healthModelName string = deployHealthModel ? names.hm : ''
