// One-time bootstrap for the single POC subscription, run by the subscription Owner
// (scripts/bootstrap-azure.sh). Everything else is deployed by pipelines with the identities
// created here, through GitHub OIDC. No client secrets anywhere.
//
// Resource groups stand in for landing zones:
//   rg-opsagent           agent's Azure pieces (Key Vault, Service Bus, Foundry, Log Analytics)
//   rg-opsagent-identity  deploy identities and their federated credentials (Owner/id-vend only,
//                         so no deploy identity can edit its own or another's credentials)
//   rg-sandbox            per-run verification stacks (stk-sbx-<runId>), deleted on expiry
//   rg-<workload>-<env>   one per workload environment: vended by infra/vending since M4
//
// Identities and rights:
//   id-vend                 Contributor + constrained RBAC Administrator + Resource Policy
//                           Contributor on the subscription (vending and governance)
//   id-deploy-opsagent      Contributor on rg-opsagent and rg-sandbox (agent LZ, sandbox cleanup)
//   id-deploy-<wl>-<env>    Contributor on rg-<wl>-<env> only
//   id-<wl>-<env>           the workload's app identity, in its own resource group, with its
//                           data-plane roles granted here (later by vending), so workload
//                           deploy identities never need to assign roles
//   id-opsagent-events      sends to the agent-triggers queue only (Azure Service Bus Data
//                           Sender on rg-opsagent): the Event Grid subscription and alert Logic
//                           App of infra/governance use it
//   agent principal         sp-opsagent-local (an app registration made by the script): Reader
//                           and Ops Agent What-If Reader (what-if only, for the drift scan) on
//                           the subscription, Contributor + constrained RBAC Administrator on
//                           rg-sandbox, data-plane roles on rg-opsagent
targetScope = 'subscription'

metadata name = 'Ops Agent bootstrap (single subscription)'
metadata description = 'Resource groups, deploy identities with GitHub OIDC, and role assignments.'

@description('Region for every resource group.')
param location string

@description('GitHub owner/repo whose workflows may use the deploy identities.')
param githubRepository string

@description('Start of the GitHub OIDC subject. With immutable subjects on (the safer setting, on for this repo) GitHub sends repo:<owner>@<ownerId>/<repo>@<repoId>; scripts/bootstrap-azure.sh reads it from GitHub.')
param githubSubjectPrefix string = 'repo:${githubRepository}'

@description('Workloads and their environments. Each gets rg-<name>-<env>, a deploy identity and an app identity. Empty since M4: workload landing zones are vended by infra/vending (deploy-vending), which uses the same names.')
param workloads array = []

@description('Object ID of the agent\'s service principal (sp-opsagent-local). Empty skips the agent\'s role assignments.')
param agentPrincipalId string = ''

@description('Object ID of the human admin (you). Gets data-plane access to rg-opsagent (Key Vault secrets, Foundry). Empty skips it.')
param adminPrincipalId string = ''

@description('Required tags. workload and environment are set per resource group.')
param tags object

// ---------- Role definitions (built-in GUIDs) ----------

var role = {
  reader: 'acdd72a7-3385-48ef-bd42-f606fba81ae7'
  contributor: 'b24988ac-6180-42a0-ab88-20f7382dd24c'
  rbacAdmin: 'f58310d9-a9f6-439a-9e8d-f62e7b41a168'
  policyContributor: '36243c78-bf99-498c-9df9-86d9f8d28608'
  acrPull: '7f951dda-4ed3-4680-a7ca-43fe172d538d'
  kvSecretsUser: '4633458b-17de-408a-b874-0445c86b69e6'
  kvSecretsOfficer: 'b86a8fe4-44ce-4948-aee5-eccb2c155cd7'
  kvCryptoUser: '12338af0-0e69-4776-bea7-57ae8d297424'
  metricsPublisher: '3913510d-42f4-4e42-8a64-420c390055eb'
  blobDataContributor: 'ba92f5b4-2d11-453d-a403-e96b0029c9fe'
  sbDataReceiver: '4f6d3b9b-027b-4f4c-9142-0e5a2a2247e0'
  sbDataSender: '69a216fc-b8fb-44d8-bc22-1f3c2cd27a39'
  azureAiUser: '53ca6127-db72-4b80-b1b0-d745d6d5456d'
  openAiUser: '5e0bd9bd-7b93-4f28-af87-19fc36ad61bd'
}

// Roles id-vend may hand out (spec: "Subscription and access"). Owner, User Access
// Administrator and RBAC Administrator are not on the list, so it cannot escalate.
var vendDelegableRoles = [
  role.reader
  role.contributor
  role.acrPull
  role.kvSecretsUser
  role.kvCryptoUser
  role.metricsPublisher
  role.blobDataContributor
  role.sbDataSender
  role.sbDataReceiver
]

// Roles the agent may hand out inside rg-sandbox, so a test app can read its own secrets and
// a test health model (M7) can read the metrics of the resources it watches.
var sandboxDelegableRoles = [
  role.reader
  role.kvSecretsUser
  role.acrPull
  role.blobDataContributor
  role.sbDataSender
  role.sbDataReceiver
]

// ABAC condition: role assignment writes and deletes only for the listed roles, and writes
// only to service principals (managed identities and app registrations).
func constrainedRbac(roleIds array) string =>
  replace(
    '''
(
 (
  !(ActionMatches{'Microsoft.Authorization/roleAssignments/write'})
 )
 OR
 (
  @Request[Microsoft.Authorization/roleAssignments:RoleDefinitionId] ForAnyOfAnyValues:GuidEquals {ROLES}
  AND
  @Request[Microsoft.Authorization/roleAssignments:PrincipalType] StringEqualsIgnoreCase 'ServicePrincipal'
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
''',
    '{ROLES}',
    '{${join(roleIds, ', ')}}'
  )

// ---------- Resource groups ----------

var platformGroups = [
  { name: 'rg-opsagent', environment: 'poc' }
  { name: 'rg-opsagent-identity', environment: 'poc' }
  { name: 'rg-sandbox', environment: 'sandbox' }
]

var workloadEnvs = flatten(map(
  workloads,
  w => map(w.environments, e => { workload: w.name, env: e, rg: 'rg-${w.name}-${e}' })
))

module platformRgs 'br/public:avm/res/resources/resource-group:0.4.4' = [
  for g in platformGroups: {
    name: 'bootstrap-${g.name}'
    params: {
      name: g.name
      location: location
      tags: union(tags, { workload: 'opsagent', environment: g.environment })
    }
  }
]

module workloadRgs 'br/public:avm/res/resources/resource-group:0.4.4' = [
  for w in workloadEnvs: {
    name: 'bootstrap-${w.rg}'
    params: {
      name: w.rg
      location: location
      tags: union(tags, { workload: w.workload, environment: w.env })
    }
  }
]

// ---------- Deploy identities (GitHub OIDC) ----------

// Each identity trusts one or more GitHub environments of this repo.
var deployers = concat(
  [
    { name: 'id-vend', githubEnvironments: ['vend'] }
    { name: 'id-deploy-opsagent', githubEnvironments: ['opsagent', 'sandbox'] }
  ],
  map(workloadEnvs, w => { name: 'id-deploy-${w.workload}-${w.env}', githubEnvironments: ['${w.workload}-${w.env}'] })
)

module deployIds 'br/public:avm/res/managed-identity/user-assigned-identity:0.6.0' = [
  for d in deployers: {
    name: 'bootstrap-${d.name}'
    scope: resourceGroup('rg-opsagent-identity')
    dependsOn: [platformRgs]
    params: {
      name: d.name
      location: location
      tags: union(tags, { workload: 'opsagent', environment: 'poc' })
      federatedIdentityCredentials: [
        for e in d.githubEnvironments: {
          name: 'github-${e}'
          issuer: 'https://token.actions.githubusercontent.com'
          subject: '${githubSubjectPrefix}:environment:${e}'
          audiences: ['api://AzureADTokenExchange']
        }
      ]
    }
  }
]

// Index helpers: deployers[0] is id-vend, [1] is id-deploy-opsagent, [2 + i] is workloadEnvs[i].
var vendIdx = 0
var opsIdx = 1

// The agent's event senders (infra/governance, module events) deliver to the queue with this
// identity: Service Bus has local auth off, and id-vend (which deploys governance) may not
// grant Service Bus roles, so the grant is made here once.
module eventsId 'br/public:avm/res/managed-identity/user-assigned-identity:0.6.0' = {
  name: 'bootstrap-id-opsagent-events'
  scope: resourceGroup('rg-opsagent-identity')
  dependsOn: [platformRgs]
  params: {
    name: 'id-opsagent-events'
    location: location
    tags: union(tags, { workload: 'opsagent', environment: 'poc' })
  }
}

module eventsSender 'br/public:avm/res/authorization/role-assignment/rg-scope:0.1.1' = {
  name: 'bootstrap-ra-opsagent-events'
  scope: resourceGroup('rg-opsagent')
  dependsOn: [platformRgs]
  params: {
    principalId: eventsId.outputs.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionIdOrName: role.sbDataSender
    description: 'id-opsagent-events: put resource change events and fired alerts on agent-triggers'
  }
}

// ---------- Workload app identities ----------

module appIds 'br/public:avm/res/managed-identity/user-assigned-identity:0.6.0' = [
  for (w, i) in workloadEnvs: {
    name: 'bootstrap-id-${w.workload}-${w.env}'
    scope: resourceGroup(w.rg)
    dependsOn: [workloadRgs]
    params: {
      name: 'id-${w.workload}-${w.env}'
      location: location
      tags: union(tags, { workload: w.workload, environment: w.env })
    }
  }
]

// ---------- Subscription-scope role assignments ----------

module vendContributor 'br/public:avm/res/authorization/role-assignment/sub-scope:0.1.1' = {
  name: 'bootstrap-ra-vend-contributor'
  params: {
    principalId: deployIds[vendIdx].outputs.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionIdOrName: role.contributor
    description: 'id-vend: create workload resource groups, identities and budgets'
  }
}

module vendRbac 'br/public:avm/res/authorization/role-assignment/sub-scope:0.1.1' = {
  name: 'bootstrap-ra-vend-rbac'
  params: {
    principalId: deployIds[vendIdx].outputs.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionIdOrName: role.rbacAdmin
    description: 'id-vend: assign a short list of roles to service principals only'
    conditionVersion: '2.0'
    condition: constrainedRbac(vendDelegableRoles)
  }
}

module vendPolicy 'br/public:avm/res/authorization/role-assignment/sub-scope:0.1.1' = {
  name: 'bootstrap-ra-vend-policy'
  params: {
    principalId: deployIds[vendIdx].outputs.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionIdOrName: role.policyContributor
    description: 'id-vend: assign Azure Policy at subscription and resource-group scope'
  }
}

module agentReader 'br/public:avm/res/authorization/role-assignment/sub-scope:0.1.1' = if (!empty(agentPrincipalId)) {
  name: 'bootstrap-ra-agent-reader'
  params: {
    principalId: agentPrincipalId
    principalType: 'ServicePrincipal'
    roleDefinitionIdOrName: role.reader
    description: 'Ops Agent: read the whole subscription (estate graph, what-if, triage)'
  }
}

// Drift scan (M5, FR-17): what-if of main against each workload environment, as the agent.
// Reader cannot call what-if (Microsoft.Resources/deployments/whatIf/action), and no built-in
// role has it without write rights, so this custom role adds only that action. What-if
// changes nothing; with --validation-level ProviderNoRbac it checks read rights only. No AVM
// module defines a role at subscription scope (avm/ptn/authorization/role-definition is
// management-group only): exception in policies/data/exceptions.yaml.
resource whatIfRole 'Microsoft.Authorization/roleDefinitions@2022-04-01' = if (!empty(agentPrincipalId)) {
  name: guid(subscription().id, 'opsagent-whatif-reader')
  properties: {
    roleName: 'Ops Agent What-If Reader'
    description: 'Preview deployments with what-if. Grants no write rights.'
    type: 'CustomRole'
    assignableScopes: [subscription().id]
    permissions: [
      {
        actions: ['Microsoft.Resources/deployments/whatIf/action']
        notActions: []
      }
    ]
  }
}

module agentWhatIf 'br/public:avm/res/authorization/role-assignment/sub-scope:0.1.1' = if (!empty(agentPrincipalId)) {
  name: 'bootstrap-ra-agent-whatif'
  params: {
    principalId: agentPrincipalId
    principalType: 'ServicePrincipal'
    roleDefinitionIdOrName: whatIfRole.id
    description: 'Ops Agent: nightly drift scan (what-if of main against each workload environment)'
  }
}

// ---------- Resource-group-scope role assignments ----------

module opsContributor 'br/public:avm/res/authorization/role-assignment/rg-scope:0.1.1' = [
  for rg in ['rg-opsagent', 'rg-sandbox']: {
    name: 'bootstrap-ra-deploy-opsagent-${rg}'
    scope: resourceGroup(rg)
    dependsOn: [platformRgs]
    params: {
      principalId: deployIds[opsIdx].outputs.principalId
      principalType: 'ServicePrincipal'
      roleDefinitionIdOrName: role.contributor
      description: 'id-deploy-opsagent: deploy the agent LZ and clean up expired sandbox stacks'
    }
  }
]

module workloadContributor 'br/public:avm/res/authorization/role-assignment/rg-scope:0.1.1' = [
  for (w, i) in workloadEnvs: {
    name: 'bootstrap-ra-deploy-${w.workload}-${w.env}'
    scope: resourceGroup(w.rg)
    dependsOn: [workloadRgs]
    params: {
      principalId: deployIds[i + 2].outputs.principalId
      principalType: 'ServicePrincipal'
      roleDefinitionIdOrName: role.contributor
      description: 'Deploy ${w.workload} to ${w.env} (own resource group only)'
    }
  }
]

// Workload app identities read secrets from the Key Vault in their own resource group.
module appKvSecrets 'br/public:avm/res/authorization/role-assignment/rg-scope:0.1.1' = [
  for (w, i) in workloadEnvs: {
    name: 'bootstrap-ra-app-${w.workload}-${w.env}'
    scope: resourceGroup(w.rg)
    dependsOn: [workloadRgs]
    params: {
      principalId: appIds[i].outputs.principalId
      principalType: 'ServicePrincipal'
      roleDefinitionIdOrName: role.kvSecretsUser
      description: '${w.workload} ${w.env} app: read its own Key Vault secrets'
    }
  }
]

var agentSandboxRoles = [
  { id: role.contributor, condition: null, purpose: 'deploy per-run verification stacks' }
  {
    id: role.rbacAdmin
    condition: constrainedRbac(sandboxDelegableRoles)
    purpose: 'grant data-plane roles to sandbox resources only'
  }
]

module agentSandbox 'br/public:avm/res/authorization/role-assignment/rg-scope:0.1.1' = [
  for (r, i) in agentSandboxRoles: if (!empty(agentPrincipalId)) {
    name: 'bootstrap-ra-agent-sandbox-${i}'
    scope: resourceGroup('rg-sandbox')
    dependsOn: [platformRgs]
    params: {
      principalId: agentPrincipalId
      principalType: 'ServicePrincipal'
      roleDefinitionIdOrName: r.id
      description: 'Ops Agent: ${r.purpose}'
      conditionVersion: r.condition == null ? null : '2.0'
      condition: r.condition
    }
  }
]

// The sandbox-cleanup job deletes leftover stacks. Contributor cannot delete role
// assignments, so a stack holding one (a landing zone sandbox run grants its app identity
// roles) failed to delete; this lets the job remove the same roles the agent may grant.
module cleanupSandboxRbac 'br/public:avm/res/authorization/role-assignment/rg-scope:0.1.1' = {
  name: 'bootstrap-ra-deploy-opsagent-sandbox-rbac'
  scope: resourceGroup('rg-sandbox')
  dependsOn: [platformRgs]
  params: {
    principalId: deployIds[opsIdx].outputs.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionIdOrName: role.rbacAdmin
    description: 'id-deploy-opsagent: delete sandbox role assignments during cleanup'
    conditionVersion: '2.0'
    condition: constrainedRbac(sandboxDelegableRoles)
  }
}

var agentOpsRoles = [
  { id: role.kvSecretsUser, purpose: 'read its own secrets (GitHub App key)' }
  { id: role.sbDataReceiver, purpose: 'receive alerts from the agent-triggers queue' }
  { id: role.azureAiUser, purpose: 'call Foundry models' }
  { id: role.openAiUser, purpose: 'call Foundry models on the OpenAI endpoint' }
]

module agentOps 'br/public:avm/res/authorization/role-assignment/rg-scope:0.1.1' = [
  for (r, i) in agentOpsRoles: if (!empty(agentPrincipalId)) {
    name: 'bootstrap-ra-agent-ops-${i}'
    scope: resourceGroup('rg-opsagent')
    dependsOn: [platformRgs]
    params: {
      principalId: agentPrincipalId
      principalType: 'ServicePrincipal'
      roleDefinitionIdOrName: r.id
      description: 'Ops Agent: ${r.purpose}'
    }
  }
]

var adminOpsRoles = [role.kvSecretsOfficer, role.azureAiUser, role.openAiUser]

module adminOps 'br/public:avm/res/authorization/role-assignment/rg-scope:0.1.1' = [
  for (r, i) in adminOpsRoles: if (!empty(adminPrincipalId)) {
    name: 'bootstrap-ra-admin-ops-${i}'
    scope: resourceGroup('rg-opsagent')
    dependsOn: [platformRgs]
    params: {
      principalId: adminPrincipalId
      principalType: 'User'
      roleDefinitionIdOrName: r
      description: 'Admin: manage agent secrets and try Foundry models'
    }
  }
]

// ---------- Outputs ----------

output identities array = [
  for (d, i) in deployers: {
    name: d.name
    githubEnvironments: d.githubEnvironments
    clientId: deployIds[i].outputs.clientId
    principalId: deployIds[i].outputs.principalId
  }
]

output appIdentities array = [
  for (w, i) in workloadEnvs: {
    name: 'id-${w.workload}-${w.env}'
    resourceGroup: w.rg
    clientId: appIds[i].outputs.clientId
    principalId: appIds[i].outputs.principalId
  }
]
