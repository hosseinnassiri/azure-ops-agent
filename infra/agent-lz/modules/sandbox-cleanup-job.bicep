// Deletes expired sandbox resource groups (rg-sbx-<runId> with a past expiresAt tag) and
// their Deployment Stacks, every 30 minutes (FR-13). Runs as id-opsagent-sbx, which has
// rights on the sandbox subscription only.
metadata name = 'Sandbox TTL cleanup job'
metadata description = 'Container Apps cron job that removes expired sandbox resource groups.'

param location string
param tags object
param environmentResourceId string
param identityResourceId string
param identityClientId string
param sandboxSubscriptionId string
param image string

module job 'br/public:avm/res/app/job:0.7.2' = {
  params: {
    name: 'caj-sandbox-cleanup'
    location: location
    tags: tags
    environmentResourceId: environmentResourceId
    workloadProfileName: 'Consumption'
    managedIdentities: { userAssignedResourceIds: [identityResourceId] }
    triggerType: 'Schedule'
    scheduleTriggerConfig: { cronExpression: '*/30 * * * *', parallelism: 1, replicaCompletionCount: 1 }
    replicaTimeout: 1800
    replicaRetryLimit: 1
    containers: [
      {
        name: 'cleanup'
        image: image
        resources: { cpu: json('0.5'), memory: '1Gi' }
        command: ['/bin/bash', '-c', loadTextContent('../../../scripts/sandbox-cleanup.sh')]
        env: [
          { name: 'AZURE_CLIENT_ID', value: identityClientId }
          { name: 'SANDBOX_SUBSCRIPTION_ID', value: sandboxSubscriptionId }
        ]
      }
    ]
  }
}

output resourceId string = job.outputs.resourceId
