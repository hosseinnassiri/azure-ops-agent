// Azure Monitor health model for one workload environment (M7). Shared by every workload's
// main.bicep, so each model has the same shape: a root entity for the workload, one entity
// per component given in `entities` (an Azure resource with Resource Health and optional
// metric signals, or a generic entity that only groups children), relationships from each
// entity to its parent, and alerts on the root.
//
// The model reads Resource Health and platform metrics as a user-assigned identity that has
// Reader on the resource group. Vending creates that identity and its role
// (id-<workload>-<env>-health, infra/vending/modules/environment.bicep): deploy identities
// can't assign roles. Root alerts have no action group by default: alert-triage finds fired
// alerts in Resource Graph.
//
// Raw resources: there is no AVM module for Microsoft.CloudHealth yet (exception in
// policies/data/exceptions.yaml). Signal counts are capped by policy (opsagent.change):
// Resource Health signals are free, metric signals are billed per month.
targetScope = 'resourceGroup'

metadata name = 'Workload health model'
metadata description = 'Azure Monitor health model: root, component entities, relationships and root alerts.'

@description('Health model name (hm-<workload>-<env>). Also the name of the root entity.')
@minLength(3)
@maxLength(44)
param name string

param location string = resourceGroup().location

param tags object = {}

@description('Display name of the root entity, for example the workload name.')
param rootDisplayName string

@description('Resource ID of the user-assigned identity the model reads signals as (Reader on the group).')
param identityResourceId string

@description('Component entities. parent is another entity\'s name, or empty for the root.')
param entities entitySpec[]

@description('Severity of the root alert when the workload is Unhealthy. Empty: no alert.')
param unhealthyAlertSeverity severity = 'Sev1'

@description('Severity of the root alert when the workload is Degraded. Empty: no alert.')
param degradedAlertSeverity severity = ''

@description('More action groups for the root alerts, in this resource group or readable by the deploy identity.')
param actionGroupIds string[] = []

@export()
type severity = '' | 'Sev0' | 'Sev1' | 'Sev2' | 'Sev3' | 'Sev4'

@export()
type thresholdRule = {
  operator: 'Equal' | 'GreaterThan' | 'GreaterThanOrEqual' | 'LessThan' | 'LessThanOrEqual' | 'NotEqual'
  threshold: int
}

@export()
type metricSignal = {
  @description('Unique within the entity.')
  name: string
  displayName: string
  metricNamespace: string
  metricName: string
  aggregationType: 'Average' | 'Count' | 'Maximum' | 'Minimum' | 'Total'
  @description('Azure Monitor metrics filter, for example statusCodeCategory eq \'5xx\'.')
  dimensionFilter: string?
  dataUnit: string
  timeGrain: string?
  refreshInterval: ('PT1M' | 'PT5M' | 'PT10M' | 'PT15M' | 'PT30M' | 'PT1H')?
  degraded: thresholdRule?
  unhealthy: thresholdRule
}

@export()
type entitySpec = {
  name: string
  displayName: string
  @description('Parent entity name. Empty: the root.')
  parent: string?
  @description('Azure resource this entity watches. Empty: a generic entity.')
  resourceId: string?
  resourceKind: string?
  @description('Standard (default); Limited: Unhealthy reaches the parent as Degraded; Suppressed: not propagated.')
  impact: ('Standard' | 'Limited' | 'Suppressed')?
  signals: metricSignal[]?
}

var authName = 'health-reader'

var alertsOn = !empty(unhealthyAlertSeverity) || !empty(degradedAlertSeverity)

// The API needs an action group on each alert, and linking one in another resource group
// needs actionGroups/read there, which deploy identities don't have (2026-12-12). So the
// model brings its own group with no receivers: the governance alert processing rule adds
// ag-opsagent to every fired alert, which is how the agent hears about it.
module alertGroup 'br/public:avm/res/insights/action-group:0.8.0' = if (alertsOn) {
  params: {
    name: 'ag-${name}'
    groupShortName: take(replace(name, '-', ''), 12)
    location: 'global'
    tags: tags
  }
}

var alertGroupIds = concat(alertsOn ? [alertGroup!.outputs.resourceId] : [], actionGroupIds)

resource model 'Microsoft.CloudHealth/healthmodels@2026-11-01' = {
  name: name
  location: location
  tags: tags
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: { '${identityResourceId}': {} }
  }
  properties: {}
}

resource auth 'Microsoft.CloudHealth/healthmodels/authenticationsettings@2026-11-01' = {
  parent: model
  name: authName
  properties: {
    authenticationKind: 'ManagedIdentity'
    displayName: 'Health model reader'
    managedIdentityName: identityResourceId
  }
}

// The root entity exists with the model and has the model's name; declaring it sets its
// display name and alerts.
resource root 'Microsoft.CloudHealth/healthmodels/entities@2026-11-01' = {
  parent: model
  name: name
  properties: {
    displayName: rootDisplayName
    canvasPosition: { x: 0, y: 0 }
    alerts: {
      unhealthy: empty(unhealthyAlertSeverity) ? null : {
        severity: unhealthyAlertSeverity
        description: '${rootDisplayName} is unhealthy (health model ${name}).'
        actionGroupIds: alertGroupIds
      }
      degraded: empty(degradedAlertSeverity) ? null : {
        severity: degradedAlertSeverity
        description: '${rootDisplayName} is degraded (health model ${name}).'
        actionGroupIds: alertGroupIds
      }
    }
  }
}

resource components 'Microsoft.CloudHealth/healthmodels/entities@2026-11-01' = [
  for (e, i) in entities: {
    parent: model
    name: e.name
    dependsOn: [auth]
    properties: {
      displayName: e.displayName
      impact: e.?impact ?? 'Standard'
      canvasPosition: { x: i * 250, y: 200 }
      signalGroups: empty(e.?resourceId ?? '') ? null : {
        azureResource: {
          authenticationSetting: authName
          azureResourceId: e.resourceId!
          azureResourceKind: e.?resourceKind
          resourceHealth: { enabled: 'Enabled' }
          signals: map(e.?signals ?? [], s => {
            signalKind: 'AzureResourceMetric'
            name: s.name
            displayName: s.displayName
            metricNamespace: s.metricNamespace
            metricName: s.metricName
            aggregationType: s.aggregationType
            dimensionFilter: s.?dimensionFilter
            dataUnit: s.dataUnit
            timeGrain: s.?timeGrain ?? 'PT5M'
            refreshInterval: s.?refreshInterval ?? 'PT5M'
            evaluationRules: {
              degradedRule: s.?degraded
              unhealthyRule: s.unhealthy
            }
          })
        }
      }
    }
  }
]

resource relationships 'Microsoft.CloudHealth/healthmodels/relationships@2026-11-01' = [
  for (e, i) in entities: {
    parent: model
    name: '${empty(e.?parent ?? '') ? 'root' : e.parent!}-to-${e.name}'
    dependsOn: [root, components]
    properties: {
      parentEntityName: empty(e.?parent ?? '') ? name : e.parent!
      childEntityName: e.name
    }
  }
]

output resourceId string = model.id
output name string = model.name
@description('Root entity name, for health_state and the post-deploy check.')
output rootEntityName string = root.name
@description('Billed metric signals in this model (Resource Health signals are free).')
output metricSignalCount int = reduce(map(entities, e => length(e.?signals ?? [])), 0, (acc, n) => acc + n)
