// One environment of a vended workload landing zone, inside its resource group
// rg-<workload>-<env>: the app identity and its data-plane roles, the health model identity
// (Reader on the group, M7), the optional VNet, and the cost guard policy. Called by ../main.bicep (as id-vend) for dev, test and prd.
//
// Sandbox mode (environmentName = 'sandbox', runId): the agent's verifier deploys this module
// into rg-sandbox to prove a landing zone request works before it opens the PR. Names then
// carry 'sbx' + 4 characters of the run, role assignments are limited to the roles the agent
// may grant there, and the policy assignment is skipped (the agent cannot assign policy).
targetScope = 'resourceGroup'

metadata name = 'Workload landing zone environment'
metadata description = 'App identity, data-plane roles, optional VNet and cost guard policy for one environment.'

@minLength(2)
@maxLength(8)
param workloadName string

@allowed(['dev', 'test', 'prd', 'sandbox'])
param environmentName string

@description('Verification run ID (sandbox mode only).')
param runId string = ''

param location string = resourceGroup().location

@description('Tags for every resource. workload and environment are added here.')
param tags object

@description('VNet address space (a /24 from the vending pool). Empty: no VNet.')
param addressPrefix string = ''

@description('Role definition GUIDs granted to the app identity on this resource group.')
param appRoleIds string[] = []

@description('Resource types this resource group may not contain (cost guard). Empty: no policy.')
param deniedResourceTypes string[] = []

var isSandbox = environmentName == 'sandbox'
var envKey = isSandbox ? 'sbx${take(uniqueString(runId), 4)}' : environmentName
var allTags = union(tags, { workload: workloadName, environment: environmentName }, isSandbox ? { runId: runId } : {})

// Roles the agent's own identity may grant inside rg-sandbox (infra/bootstrap,
// sandboxDelegableRoles). Other roles are left out of sandbox runs, not failed.
var sandboxGrantable = [
  'acdd72a7-3385-48ef-bd42-f606fba81ae7' // Reader
  '4633458b-17de-408a-b874-0445c86b69e6' // Key Vault Secrets User
  '7f951dda-4ed3-4680-a7ca-43fe172d538d' // AcrPull
  'ba92f5b4-2d11-453d-a403-e96b0029c9fe' // Storage Blob Data Contributor
  '69a216fc-b8fb-44d8-bc22-1f3c2cd27a39' // Azure Service Bus Data Sender
  '4f6d3b9b-027b-4f4c-9142-0e5a2a2247e0' // Azure Service Bus Data Receiver
]
var roles = isSandbox ? filter(appRoleIds, r => contains(sandboxGrantable, r)) : appRoleIds

module appId 'br/public:avm/res/managed-identity/user-assigned-identity:0.6.0' = {
  name: 'lz-id-${workloadName}-${envKey}'
  params: {
    name: 'id-${workloadName}-${envKey}'
    location: location
    tags: allTags
  }
}

module appRoles 'br/public:avm/res/authorization/role-assignment/rg-scope:0.1.1' = [
  for r in roles: {
    name: 'lz-ra-app-${envKey}-${take(r, 8)}'
    params: {
      principalId: appId.outputs.principalId
      principalType: 'ServicePrincipal'
      roleDefinitionIdOrName: r
      description: '${workloadName} ${environmentName} app identity'
    }
  }
]

// Identity of the workload's Azure Monitor health model (M7). The model reads Resource Health
// and platform metrics of the resources in this group, which needs Reader; deploy identities
// can't assign roles, so vending creates the identity and the role and the workload's stack
// only references it.
var readerRoleId = 'acdd72a7-3385-48ef-bd42-f606fba81ae7'

module healthId 'br/public:avm/res/managed-identity/user-assigned-identity:0.6.0' = {
  name: 'lz-id-${workloadName}-${envKey}-health'
  params: {
    name: 'id-${workloadName}-${envKey}-health'
    location: location
    tags: allTags
  }
}

module healthReader 'br/public:avm/res/authorization/role-assignment/rg-scope:0.1.1' = {
  name: 'lz-ra-health-${envKey}'
  params: {
    principalId: healthId.outputs.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionIdOrName: readerRoleId
    description: '${workloadName} ${environmentName} health model identity'
  }
}

// Two subnets out of the /24: apps (a /25, delegated to Container Apps workload-profile
// environments, which need at least a /27) and private endpoints (a /27). The rest is spare.
// No NAT Gateway, NSG flow logs or private DNS: VNets and subnets cost nothing; those do.
module vnet 'br/public:avm/res/network/virtual-network:0.10.2' = if (!empty(addressPrefix)) {
  name: 'lz-vnet-${workloadName}-${envKey}'
  params: {
    name: 'vnet-${workloadName}-${envKey}'
    location: location
    tags: allTags
    addressPrefixes: [addressPrefix]
    subnets: [
      {
        name: 'snet-apps'
        addressPrefix: cidrSubnet(addressPrefix, 25, 0)
        delegation: 'Microsoft.App/environments'
        defaultOutboundAccess: false
      }
      {
        name: 'snet-pe'
        addressPrefix: cidrSubnet(addressPrefix, 27, 4)
        privateEndpointNetworkPolicies: 'Enabled'
        defaultOutboundAccess: false
      }
    ]
  }
}

// Built-in "Not allowed resource types": blocks the expensive types on the 50 a month credit.
module costGuard 'br/public:avm/res/authorization/policy-assignment/rg-scope:0.1.0' = if (!isSandbox && !empty(deniedResourceTypes)) {
  name: 'lz-policy-${workloadName}-${envKey}'
  params: {
    name: 'opsagent-lz-cost-guard'
    displayName: 'Ops Agent: ${workloadName} ${environmentName} cost guard'
    description: 'Resource types this landing zone may not deploy (vending, infra/vending).'
    policyDefinitionId: '/providers/Microsoft.Authorization/policyDefinitions/6c112d4e-5bc7-47ae-a041-ea2d9dccd749'
    location: location
    parameters: { listOfResourceTypesNotAllowed: { value: deniedResourceTypes } }
    nonComplianceMessages: [{ message: 'Not allowed in this landing zone (cost guard). Ask for a vending change.' }]
    managedIdentities: { systemAssigned: false }
  }
}

output appIdentityName string = 'id-${workloadName}-${envKey}'
output appIdentityClientId string = appId.outputs.clientId
output appIdentityPrincipalId string = appId.outputs.principalId
output healthIdentityName string = 'id-${workloadName}-${envKey}-health'
output vnetResourceId string = !empty(addressPrefix) ? vnet!.outputs.resourceId : ''
