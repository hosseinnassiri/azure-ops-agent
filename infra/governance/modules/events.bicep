// Event triggers for the agent (M5): resource changes and fired alerts go to the agent's
// Service Bus queue (agent-triggers, infra/agent-lz), where `opsagent jobs serve` (and,
// once hosted, an event-driven Container Apps job) picks them up. Routing only: the agent
// ignores what it does not handle (opsagent_agent.events), and the nightly scan and hourly
// alert poll still run, so a lost event only delays the work.
//
// Deployed into rg-opsagent by the governance stack (id-vend): the event subscription is on
// the subscription and the alert processing rule covers it, which the agent LZ's own deploy
// identity (Contributor on rg-opsagent only) cannot create. Both senders use the managed
// identity id-opsagent-events, which infra/bootstrap gives Azure Service Bus Data Sender on
// rg-opsagent (the namespace has local auth off, so no keys).
targetScope = 'resourceGroup'

@description('Region of the Logic App.')
param location string

@description('Service Bus namespace in this resource group. Default: the name infra/agent-lz gives it.')
param serviceBusNamespace string = 'sbns-opsagent-${take(uniqueString(resourceGroup().id), 6)}'

@description('Queue the agent reads.')
param queueName string = 'agent-triggers'

@description('Resource ID of id-opsagent-events (infra/bootstrap).')
param senderIdentityId string

@description('Resource groups whose alerts are not the agent\'s business (sandbox runs).')
param excludedResourceGroups array = ['rg-sandbox']

param tags object

var queueId = resourceId('Microsoft.ServiceBus/namespaces/queues', serviceBusNamespace, queueName)
var logicAppName = 'logic-opsagent-alerts'

// ---------- Resource changes: Event Grid on the subscription -> queue ----------

// Workload resource groups and their resources; deployments and stacks are the pipeline's
// bookkeeping. Writes by the deploy identities are dropped by the agent (the
// caller is in the event data, which Event Grid filters cannot match by name prefix).
module changes 'br/public:avm/res/event-grid/system-topic:0.7.0' = {
  params: {
    name: 'evgt-opsagent-subscription'
    location: 'global'
    source: subscription().id
    topicType: 'Microsoft.Resources.Subscriptions'
    tags: tags
    managedIdentities: { userAssignedResourceIds: [senderIdentityId] }
    eventSubscriptions: [
      {
        name: 'workload-changes'
        eventDeliverySchema: 'EventGridSchema'
        deliveryWithResourceIdentity: {
          identity: { type: 'UserAssigned', userAssignedIdentity: senderIdentityId }
          destination: { endpointType: 'ServiceBusQueue', properties: { resourceId: queueId } }
        }
        filter: {
          includedEventTypes: [
            'Microsoft.Resources.ResourceWriteSuccess'
            'Microsoft.Resources.ResourceDeleteSuccess'
          ]
          enableAdvancedFilteringOnArrays: true
          advancedFilters: [
            // Every resource group but the agent's own (sandbox runs would flood the
            // queue); the group itself counts too (its required tags). The agent keeps
            // only rg-<workload>-<dev|test|prd>.
            {
              operatorType: 'StringContains'
              key: 'subject'
              values: ['/resourceGroups/rg-']
            }
            {
              operatorType: 'StringNotContains'
              key: 'subject'
              values: ['/resourceGroups/rg-sandbox', '/resourceGroups/rg-opsagent']
            }
            {
              operatorType: 'StringNotContains'
              key: 'data.operationName'
              values: ['Microsoft.Resources/deployments', 'Microsoft.Resources/deploymentStacks']
            }
          ]
        }
        retryPolicy: { maxDeliveryAttempts: 10, eventTimeToLiveInMinutes: 1440 }
      }
    ]
  }
}

// ---------- Alerts: processing rule -> action group -> Logic App -> queue ----------

// An action group cannot write to Service Bus, so a consumption Logic App (pay per run) puts
// the common alert schema payload on the queue with the sender identity.
module alertForwarder 'br/public:avm/res/logic/workflow:0.6.0' = {
  params: {
    name: logicAppName
    location: location
    tags: tags
    managedIdentities: { userAssignedResourceIds: [senderIdentityId] }
    workflowTriggers: {
      manual: {
        type: 'Request'
        kind: 'Http'
        inputs: { schema: {} }
      }
    }
    workflowActions: {
      send: {
        type: 'Http'
        runAfter: {}
        inputs: {
          method: 'POST'
          uri: 'https://${serviceBusNamespace}.servicebus.windows.net/${queueName}/messages'
          headers: { 'Content-Type': 'application/json' }
          body: { trigger: 'alert', payload: '@triggerBody()' }
          authentication: {
            type: 'ManagedServiceIdentity'
            identity: senderIdentityId
            audience: 'https://servicebus.azure.net'
          }
        }
      }
    }
  }
}

// The trigger's callback URL holds its key; it is read at deploy time and kept in the action
// group only, never in an output. The read waits for alertForwarder: without dependsOn ARM
// reads the existing trigger at the start of the deployment, and the first deploy failed with
// WorkflowNotFound (2026-12-12).
resource alertTrigger 'Microsoft.Logic/workflows/triggers@2019-05-01' existing = {
  name: '${logicAppName}/manual'
  dependsOn: [alertForwarder]
}

module actionGroup 'br/public:avm/res/insights/action-group:0.8.0' = {
  dependsOn: [alertForwarder]
  params: {
    name: 'ag-opsagent'
    groupShortName: 'opsagent'
    location: 'global'
    tags: tags
    logicAppReceivers: [
      {
        name: 'agent-triggers'
        resourceId: resourceId('Microsoft.Logic/workflows', logicAppName)
        callbackUrl: alertTrigger.listCallbackUrl().value
        useCommonAlertSchema: true
      }
    ]
  }
}

// Every alert in the subscription reaches the agent without each workload's alert rules
// knowing about it (they keep no action group of their own).
module alertsToAgent 'br/public:avm/res/alerts-management/action-rule:0.2.4' = {
  params: {
    name: 'apr-opsagent-alerts'
    aprDescription: 'Adds the Ops Agent action group to every fired alert outside the sandbox.'
    scopes: [subscription().id]
    tags: tags
    actions: [
      {
        actionType: 'AddActionGroups'
        actionGroupIds: [actionGroup.outputs.resourceId]
      }
    ]
    conditions: [
      {
        field: 'TargetResourceGroup'
        operator: 'DoesNotContain'
        values: [for rg in excludedResourceGroups: '/resourceGroups/${rg}']
      }
    ]
  }
}

output systemTopicName string = changes.outputs.name
output actionGroupId string = actionGroup.outputs.resourceId
