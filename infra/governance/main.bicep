// Subscription governance for the POC: Azure Policy assignments and budgets. Deployed as the
// subscription-scope Deployment Stack stk-governance by deploy-governance, as id-vend.
//
// Azure Policy is the backstop; OPA (policies/) checks the same rules earlier, on every PR.
targetScope = 'subscription'

metadata name = 'Ops Agent governance (subscription)'
metadata description = 'Allowed locations, required and inherited tags, Key Vault RBAC, sandbox cost guard, budgets (subscription actual and forecast, agent LZ, sandbox), and the agent\'s event triggers.'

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

@description('Monthly budget for the agent landing zone (rg-opsagent: Foundry model tokens, Key Vault, Service Bus, Log Analytics). Billed counterpart of the agent\'s own monthly model cap (OPSAGENT_BUDGET_MONTHLY_MODEL_COST), which acts in time; this one shows what Azure actually billed.')
@minValue(1)
param agentBudget int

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
  keyVaultRbac: '/providers/Microsoft.Authorization/policyDefinitions/12d4fa5e-1f9f-4c21-97a9-b99b3c6611b5'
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

// ---------- Key Vault permission model ----------
// Turning a vault from Azure RBAC to access policies lets anyone with vaults/write grant
// themselves data access, and the workload deploy identities (Contributor) cannot turn it
// back: that needs unrestricted roleAssignments/write (Owner). So it is denied up front, for
// everyone, instead of being left to the drift scan. Every vault here is AVM with
// enableRbacAuthorization: true. Deny only acts on create and update requests; a vault
// already on access policies shows as non-compliant and needs an Owner to switch it back.

module keyVaultRbac 'br/public:avm/res/authorization/policy-assignment/sub-scope:0.1.0' = {
  name: 'gov-keyvault-rbac'
  params: {
    name: 'opsagent-keyvault-rbac'
    displayName: 'Ops Agent: Key Vault must use the Azure RBAC permission model'
    description: 'Denies vaults that use access policies (creating one, or switching one to them).'
    policyDefinitionId: builtIn.keyVaultRbac
    location: location
    parameters: { effect: { value: 'Deny' } }
    nonComplianceMessages: [{ message: 'Key Vaults use the Azure RBAC permission model (enableRbacAuthorization: true). Change it through a pull request, not the portal.' }]
  }
}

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

// Forecast: warns early in the month when the run rate would exceed the credit, before the
// actual-spend thresholds above fire. Separate budget because thresholdType is per budget.
module subscriptionForecastAlerts 'br/public:avm/res/consumption/budget:0.3.8' = {
  name: 'gov-budget-subscription-forecast'
  params: {
    name: 'budget-opsagent-subscription-forecast'
    amount: subscriptionBudget
    category: 'Cost'
    resetPeriod: 'Monthly'
    startDate: budgetStartDate
    thresholdType: 'Forecasted'
    thresholds: [90, 100]
    contactEmails: budgetContactEmails
    location: location
  }
}

module agentBudgetAlerts 'br/public:avm/res/consumption/budget:0.3.8' = {
  name: 'gov-budget-agent'
  params: {
    name: 'budget-opsagent-agent'
    amount: agentBudget
    category: 'Cost'
    resetPeriod: 'Monthly'
    startDate: budgetStartDate
    thresholds: [50, 80, 100]
    contactEmails: budgetContactEmails
    resourceGroupFilter: [agentResourceGroup]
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
