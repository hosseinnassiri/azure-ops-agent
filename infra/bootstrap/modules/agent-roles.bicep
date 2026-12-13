// The Ops Agent's rights, for one principal. Bootstrap grants them to each identity the agent
// runs as: sp-opsagent-local (an app registration with a certificate, on a PC) and
// id-opsagent (the managed identity of the agent's Container Apps jobs, M8).
targetScope = 'subscription'

@description('Object ID of the principal.')
param principalId string

@description('Who it is, for the role assignment descriptions (e.g. "sp-opsagent-local").')
param label string

@description('Resource ID of the Ops Agent What-If Reader role (defined in main.bicep).')
param whatIfRoleId string

@description('Built-in role GUIDs used here (main.bicep role map).')
param role object

@description('ABAC condition limiting the RBAC Administrator role in rg-sandbox.')
param sandboxRbacCondition string

module reader 'br/public:avm/res/authorization/role-assignment/sub-scope:0.1.1' = {
  name: 'agent-${label}-reader'
  params: {
    principalId: principalId
    principalType: 'ServicePrincipal'
    roleDefinitionIdOrName: role.reader
    description: 'Ops Agent: read the whole subscription (estate graph, what-if, triage)'
  }
}

module whatIf 'br/public:avm/res/authorization/role-assignment/sub-scope:0.1.1' = {
  name: 'agent-${label}-whatif'
  params: {
    principalId: principalId
    principalType: 'ServicePrincipal'
    roleDefinitionIdOrName: whatIfRoleId
    description: 'Ops Agent: nightly drift scan (what-if of main against each workload environment)'
  }
}

var sandboxRoles = [
  { id: role.contributor, condition: null, purpose: 'deploy per-run verification stacks' }
  {
    id: role.rbacAdmin
    condition: sandboxRbacCondition
    purpose: 'grant data-plane roles to sandbox resources only'
  }
]

module sandbox 'br/public:avm/res/authorization/role-assignment/rg-scope:0.1.1' = [
  for (r, i) in sandboxRoles: {
    name: 'agent-${label}-sandbox-${i}'
    scope: resourceGroup('rg-sandbox')
    params: {
      principalId: principalId
      principalType: 'ServicePrincipal'
      roleDefinitionIdOrName: r.id
      description: 'Ops Agent: ${r.purpose}'
      conditionVersion: r.condition == null ? null : '2.0'
      condition: r.condition
    }
  }
]

var opsRoles = [
  { id: role.kvSecretsUser, purpose: 'read its own secrets (GitHub App key)' }
  { id: role.sbDataReceiver, purpose: 'receive alerts from the agent-triggers queue' }
  { id: role.azureAiUser, purpose: 'call Foundry models' }
  { id: role.openAiUser, purpose: 'call Foundry models on the OpenAI endpoint' }
]

module ops 'br/public:avm/res/authorization/role-assignment/rg-scope:0.1.1' = [
  for (r, i) in opsRoles: {
    name: 'agent-${label}-ops-${i}'
    scope: resourceGroup('rg-opsagent')
    params: {
      principalId: principalId
      principalType: 'ServicePrincipal'
      roleDefinitionIdOrName: r.id
      description: 'Ops Agent: ${r.purpose}'
    }
  }
]
