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

@description('Container image for the API.')
param apiImage string = 'mcr.microsoft.com/k8se/quickstart:latest'

@description('Port the API container listens on.')
param apiPort int = 80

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

@description('Percentage of the Log Analytics daily cap that fires the ingestion alert.')
@minValue(1)
@maxValue(100)
param logQuotaPercentThreshold int = 80

@description('Environment revision provisioning failures in 15 minutes that fire the alert.')
@minValue(0)
param environmentProvisioningFailureThreshold int = 0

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
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsWorkspaceResourceId: law.outputs.resourceId
    }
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
              path: '/'
              port: apiPort
            }
            initialDelaySeconds: 5
            periodSeconds: 30
            failureThreshold: 3
          }
          {
            type: 'Readiness'
            httpGet: {
              path: '/'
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

module logQuotaAlert 'br/public:avm/res/insights/metric-alert:0.4.1' = if (alertsEnabled && !isSandbox) {
  params: {
    name: 'alert-${workloadName}-${envKey}-log-quota'
    alertDescription: 'Log Analytics daily ingestion approaches the configured cap.'
    severity: 3
    evaluationFrequency: 'PT5M'
    windowSize: 'PT15M'
    scopes: [
      law.outputs.resourceId
    ]
    targetResourceType: 'Microsoft.OperationalInsights/workspaces'
    targetResourceRegion: location
    tags: allTags
    criteria: {
      'odata.type': 'Microsoft.Azure.Monitor.SingleResourceMultipleMetricCriteria'
      allof: [
        {
          criterionType: 'StaticThresholdCriterion'
          name: 'log-ingestion-cap'
          metricNamespace: 'Microsoft.OperationalInsights/workspaces'
          metricName: 'Daily Cap Utilization Percentage'
          operator: 'GreaterThan'
          threshold: logQuotaPercentThreshold
          timeAggregation: 'Maximum'
        }
      ]
    }
  }
}

module envProvisioningFailures 'br/public:avm/res/insights/metric-alert:0.4.1' = if (alertsEnabled && !isSandbox) {
  params: {
    name: 'alert-${workloadName}-${envKey}-env-provisioning'
    alertDescription: 'Container Apps environment revision provisioning failures exceeded the threshold in 15 minutes.'
    severity: 2
    evaluationFrequency: 'PT5M'
    windowSize: 'PT15M'
    scopes: [
      cae.outputs.resourceId
    ]
    targetResourceType: 'Microsoft.App/managedEnvironments'
    targetResourceRegion: location
    tags: allTags
    criteria: {
      'odata.type': 'Microsoft.Azure.Monitor.SingleResourceMultipleMetricCriteria'
      allof: [
        {
          criterionType: 'StaticThresholdCriterion'
          name: 'revision-provisioning-failures'
          metricNamespace: 'Microsoft.App/managedEnvironments'
          metricName: 'Revision Provisioning Failures'
          operator: 'GreaterThan'
          threshold: environmentProvisioningFailureThreshold
          timeAggregation: 'Total'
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
          metricName: 'Container Restart Count'
          operator: 'GreaterThan'
          threshold: replicaRestartThreshold
          timeAggregation: 'Total'
        }
      ]
    }
  }
}

output apiUrl string = 'https://${api.outputs.fqdn}'
output healthUrl string = 'https://${api.outputs.fqdn}/'
