// Subscription governance for the POC: Azure Policy assignments and budgets. Deployed as the
// subscription-scope Deployment Stack stk-governance by deploy-governance, as id-vend.
//
// Azure Policy is the backstop; OPA (policies/) checks the same rules earlier, on every PR.
targetScope = 'subscription'

metadata name = 'Ops Agent governance (subscription)'
metadata description = 'Allowed locations, required and inherited tags, sandbox cost guard, budgets, and the agent\'s event triggers.'

param location string

@description('Regions resources and resource groups may use. "global" resources are always allowed.')
param allowedLocations array

@description('Tags every resource group must carry. Resources inherit them when missing.')
param requiredTags array = ['workload', 'environment', 'owner', 'costCenter']

@description('Deny resource groups without the required tags. Off by default: Azure creates some groups itself (NetworkWatcherRG, DefaultResourceGroup-*), so start in audit mode and switch on once they are tagged or excluded.')
param enforceRequiredTags bool = false

@description('Monthly subscription budget in the billing currency (Visual Studio credit: 50).')
@minValue(1)
param subscriptionBudget int

@description('Monthly budget for rg-sandbox. Verification runs delete their stacks when they end, so this is an alert for leaks, not an allowance.')
@minValue(1)
param sandboxBudget int

@description('Resource group of the agent\'s verification runs.')
param sandboxResourceGroup string = 'rg-sandbox'

@description('Resource types rg-sandbox may not contain. Defaults to the list the OPA sandbox cost rules use, so both stay in step.')
param sandboxDeniedTypes array = loadYamlContent('../../policies/data/config.yaml', '$.opsagent_config.sandbox.denied_types')

@description('Who gets budget alerts.')
param budgetContactEmails array

@description('First day of the budget period (yyyy-MM-01). Must not be in the past at first deploy.')
param budgetStartDate string

@description('Route resource changes and fired alerts to the agent\'s queue (needs id-opsagent-events from infra/bootstrap).')
param agentEvents bool = true

@description('Resource group of the agent landing zone (Service Bus namespace, infra/agent-lz).')
param agentResourceGroup string = 'rg-opsagent'

var builtIn = {
  allowedLocations: '/providers/Microsoft.Authorization/policyDefinitions/e56962a6-4747-49cd-b67b-bf8b01975c4c'
  allowedRgLocations: '/providers/Microsoft.Authorization/policyDefinitions/e765b5de-1225-4ba3-bd56-1ac6695af988'
  requireRgTag: '/providers/Microsoft.Authorization/policyDefinitions/96670d01-0a4d-4649-9c89-2d3abc0a5025'
  inheritRgTag: '/providers/Microsoft.Authorization/policyDefinitions/ea3f2387-9b95-492a-a190-fcdc54f7b070'
}
var contributorRoleId = '/providers/Microsoft.Authorization/roleDefinitions/b24988ac-6180-42a0-ab88-20f7382dd24c'

// ---------- Locations ----------

module allowedLocationsAssignment 'br/public:avm/res/authorization/policy-assignment/sub-scope:0.1.0' = {
  name: 'gov-allowed-locations'
  params: {
    name: 'opsagent-allowed-locations'
    displayName: 'Ops Agent: allowed locations'
    description: 'Resources may only be created in the POC regions.'
    policyDefinitionId: builtIn.allowedLocations
    location: location
    parameters: { listOfAllowedLocations: { value: allowedLocations } }
    nonComplianceMessages: [{ message: 'Use one of the POC regions: ${join(allowedLocations, ', ')}.' }]
  }
}

module allowedRgLocationsAssignment 'br/public:avm/res/authorization/policy-assignment/sub-scope:0.1.0' = {
  name: 'gov-allowed-rg-locations'
  params: {
    name: 'opsagent-allowed-rg-locations'
    displayName: 'Ops Agent: allowed resource group locations'
    description: 'Resource groups may only be created in the POC regions.'
    policyDefinitionId: builtIn.allowedRgLocations
    location: location
    parameters: { listOfAllowedLocations: { value: allowedLocations } }
  }
}

// ---------- Tags ----------

module requireTag 'br/public:avm/res/authorization/policy-assignment/sub-scope:0.1.0' = [
  for tag in requiredTags: {
    name: 'gov-require-rg-tag-${tag}'
    params: {
      name: 'opsagent-rg-tag-${toLower(tag)}'
      displayName: 'Ops Agent: resource groups need tag ${tag}'
      policyDefinitionId: builtIn.requireRgTag
      location: location
      enforcementMode: enforceRequiredTags ? 'Default' : 'DoNotEnforce'
      parameters: { tagName: { value: tag } }
    }
  }
]

// Modify effect: needs a managed identity with Contributor to add the tag.
module inheritTag 'br/public:avm/res/authorization/policy-assignment/sub-scope:0.1.0' = [
  for tag in requiredTags: {
    name: 'gov-inherit-rg-tag-${tag}'
    params: {
      name: 'opsagent-inherit-${toLower(tag)}'
      displayName: 'Ops Agent: inherit tag ${tag} from the resource group'
      policyDefinitionId: builtIn.inheritRgTag
      location: location
      parameters: { tagName: { value: tag } }
      managedIdentities: { systemAssigned: true }
      roleDefinitionIds: [contributorRoleId]
    }
  }
]

// ---------- Sandbox cost guard ----------
// Backstop for the OPA sandbox cost rules (policies/rego/opsagent/change/sandbox_cost.rego),
// which also limit sizes; this denies the expensive types for anyone deploying to rg-sandbox.

module sandboxCostGuard 'br/public:avm/res/authorization/policy-assignment/rg-scope:0.1.0' = {
  name: 'gov-sandbox-cost-guard'
  scope: resourceGroup(sandboxResourceGroup)
  params: {
    name: 'opsagent-sandbox-cost-guard'
    displayName: 'Ops Agent: sandbox cost guard'
    description: 'Expensive resource types are not allowed in the verification sandbox.'
    policyDefinitionId: '/providers/Microsoft.Authorization/policyDefinitions/6c112d4e-5bc7-47ae-a041-ea2d9dccd749'
    location: location
    parameters: { listOfResourceTypesNotAllowed: { value: sandboxDeniedTypes } }
    nonComplianceMessages: [{ message: 'Not allowed in the sandbox (cost). See policies/data/config.yaml, opsagent_config.sandbox.' }]
    managedIdentities: { systemAssigned: false }
  }
}

// ---------- Budgets ----------

module subscriptionBudgetAlerts 'br/public:avm/res/consumption/budget:0.3.8' = {
  name: 'gov-budget-subscription'
  params: {
    name: 'budget-opsagent-subscription'
    amount: subscriptionBudget
    category: 'Cost'
    resetPeriod: 'Monthly'
    startDate: budgetStartDate
    thresholds: [50, 80, 100]
    contactEmails: budgetContactEmails
    location: location
  }
}

module sandboxBudgetAlerts 'br/public:avm/res/consumption/budget:0.3.8' = {
  name: 'gov-budget-sandbox'
  params: {
    name: 'budget-opsagent-sandbox'
    amount: sandboxBudget
    category: 'Cost'
    resetPeriod: 'Monthly'
    startDate: budgetStartDate
    thresholds: [50, 80, 100]
    contactEmails: budgetContactEmails
    resourceGroupFilter: ['rg-sandbox']
    location: location
  }
}

// ---------- Agent event triggers (M5) ----------

module agentEventRouting 'modules/events.bicep' = if (agentEvents) {
  name: 'gov-agent-events'
  scope: resourceGroup(agentResourceGroup)
  params: {
    location: location
    // At subscription scope a 3-argument resourceId reads the first one as a subscription
    // ID, so the subscription is given explicitly.
    senderIdentityId: resourceId(
      subscription().subscriptionId,
      'rg-opsagent-identity',
      'Microsoft.ManagedIdentity/userAssignedIdentities',
      'id-opsagent-events'
    )
    tags: { workload: 'opsagent', environment: 'poc' }
  }
}
