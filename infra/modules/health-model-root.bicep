// Root entity of a health model, with its alerts. A nested deployment of health-model.bicep
// so that ARM validates it only when it starts, after the model's action group exists: in one
// deployment the CloudHealth preflight rejected the root entity while the group it names was
// still to be created (2026-12-13).

metadata name = 'Health model root entity'
metadata description = 'Root entity of an Azure Monitor health model: display name and root alerts.'

type severity = '' | 'Sev0' | 'Sev1' | 'Sev2' | 'Sev3' | 'Sev4'

@description('Health model name. The root entity has the same name.')
param modelName string

@description('Display name of the root entity.')
param displayName string

@description('Severity of the alert when the workload is Unhealthy. Empty: no alert.')
param unhealthyAlertSeverity severity

@description('Severity of the alert when the workload is Degraded. Empty: no alert.')
param degradedAlertSeverity severity

@description('Action groups for the alerts. The API needs at least one when an alert is on.')
param actionGroupIds string[]

resource model 'Microsoft.CloudHealth/healthmodels@2026-11-01' existing = {
  name: modelName
}

resource root 'Microsoft.CloudHealth/healthmodels/entities@2026-11-01' = {
  parent: model
  name: modelName
  properties: {
    displayName: displayName
    // Set, so what-if doesn't show the service default as a change.
    impact: 'Standard'
    canvasPosition: { x: 0, y: 0 }
    alerts: {
      unhealthy: empty(unhealthyAlertSeverity) ? null : {
        severity: unhealthyAlertSeverity
        description: '${displayName} is unhealthy (health model ${modelName}).'
        actionGroupIds: actionGroupIds
      }
      degraded: empty(degradedAlertSeverity) ? null : {
        severity: degradedAlertSeverity
        description: '${displayName} is degraded (health model ${modelName}).'
        actionGroupIds: actionGroupIds
      }
    }
  }
}

output name string = root.name
