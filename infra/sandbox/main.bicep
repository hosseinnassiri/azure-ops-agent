// Sandbox subscription guardrails (M0): budget with alerts, and rights for the sandbox
// identity (id-opsagent-sbx) on this subscription only. Deployed as a subscription-scope
// Deployment Stack into the sandbox subscription.
targetScope = 'subscription'

metadata name = 'Ops Agent sandbox subscription'
metadata description = 'Budget and sandbox identity rights for TTL resource groups.'

@description('Principal ID of id-opsagent-sbx (output of infra/agent-lz).')
param sandboxIdentityPrincipalId string

@description('Principal ID of id-opsagent (output of infra/agent-lz). Gets Reader for what-if and checks.')
param agentIdentityPrincipalId string

@description('OPEN DECISION: monthly sandbox spend cap in the billing currency.')
@minValue(1)
param monthlyBudget int

@description('Who gets budget alerts.')
param budgetContactEmails array

@description('First day of the budget period (yyyy-MM-01). Must not be in the past at first deploy.')
param budgetStartDate string

// Roles id-opsagent-sbx may hand out inside the sandbox, e.g. so a test app's identity can
// read its own Key Vault. Owner, User Access Administrator and RBAC Administrator are excluded.
var delegableRoleIds = [
  '4633458b-17de-408a-b874-0445c86b69e6' // Key Vault Secrets User
  '7f951dda-4ed3-4680-a7ca-43fe172d538d' // AcrPull
  'ba92f5b4-2d11-453d-a403-e96b0029c9fe' // Storage Blob Data Contributor
  '69a216fc-b8fb-44d8-bc22-1f3c2cd27a39' // Azure Service Bus Data Sender
  '4f6d3b9b-027b-4f4c-9142-0e5a2a2247e0' // Azure Service Bus Data Receiver
]
var delegableRoleList = join(delegableRoleIds, ', ')

var constrainedRbacCondition = '''
(
 (
  !(ActionMatches{'Microsoft.Authorization/roleAssignments/write'})
 )
 OR
 (
  @Request[Microsoft.Authorization/roleAssignments:RoleDefinitionId] ForAnyOfAnyValues:GuidEquals {ROLES}
 )
)
AND
(
 (
  !(ActionMatches{'Microsoft.Authorization/roleAssignments/delete'})
 )
 OR
 (
  @Resource[Microsoft.Authorization/roleAssignments:RoleDefinitionId] ForAnyOfAnyValues:GuidEquals {ROLES}
 )
)
'''

module sbxContributor 'br/public:avm/res/authorization/role-assignment/sub-scope:0.1.1' = {
  params: {
    principalId: sandboxIdentityPrincipalId
    principalType: 'ServicePrincipal'
    roleDefinitionIdOrName: 'Contributor'
    description: 'Ops Agent sandbox identity: deploy TTL resource groups and their stacks'
  }
}

module sbxRbac 'br/public:avm/res/authorization/role-assignment/sub-scope:0.1.1' = {
  params: {
    principalId: sandboxIdentityPrincipalId
    principalType: 'ServicePrincipal'
    roleDefinitionIdOrName: 'Role Based Access Control Administrator'
    description: 'Ops Agent sandbox identity: assign data-plane roles to sandbox resources only'
    conditionVersion: '2.0'
    condition: replace(constrainedRbacCondition, '{ROLES}', '{${delegableRoleList}}')
  }
}

module agentReader 'br/public:avm/res/authorization/role-assignment/sub-scope:0.1.1' = {
  params: {
    principalId: agentIdentityPrincipalId
    principalType: 'ServicePrincipal'
    roleDefinitionIdOrName: 'Reader'
    description: 'Ops Agent: read the sandbox'
  }
}

module budget 'br/public:avm/res/consumption/budget:0.3.8' = {
  params: {
    name: 'budget-opsagent-sandbox'
    amount: monthlyBudget
    category: 'Cost'
    resetPeriod: 'Monthly'
    startDate: budgetStartDate
    thresholds: [50, 80, 100]
    contactEmails: budgetContactEmails
  }
}
