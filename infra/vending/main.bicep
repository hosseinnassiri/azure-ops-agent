// Workload landing zone vending (M4) for the single POC subscription. One workload per
// deployment, as the subscription Deployment Stack stk-lz-<workload>, deployed by
// deploy-vending as id-vend. The request is a parameters file in the workload's own folder,
// workloads/<workload>/landing-zone.bicepparam, so the agent asks for a landing zone with an
// ordinary pull request under workloads/ and the pipeline does the privileged part.
//
// Per environment (dev, test, prd):
//   rg-<workload>-<env>          resource group with the required tags
//   id-<workload>-<env>          app identity in that group, with its data-plane roles
//   vnet-<workload>-<env>        optional VNet (a /24 from the vending pool, two subnets)
//   opsagent-lz-cost-guard       policy: resource types the group may not contain
//   id-deploy-<workload>-<env>   deploy identity in rg-opsagent-identity, trusted by the
//                                GitHub environment <workload>-<env> (OIDC), Contributor on
//                                its group only
//   budget-<workload>-<env>      monthly budget on the group, alerts at 50/80/100%
//
// Rules on the request (name, environments, budget envelope, address pool, roles, cost guard)
// are in policies/rego/opsagent/vending; CI and the verifier check them before this runs.
// id-vend's role assignment rights are limited by an ABAC condition (infra/bootstrap), so even
// a bad request cannot hand out Owner or User Access Administrator.
targetScope = 'subscription'

metadata name = 'Workload landing zone (vending)'
metadata description = 'Resource groups, identities, roles, network, policy and budgets for one workload.'

@description('Workload name: 2 to 8 lower-case letters or digits, starting with a letter.')
@minLength(2)
@maxLength(8)
param workloadName string

@description('Environments to vend.')
param environments environmentSpec[]

param location string

@description('Owner tag value (a person or team).')
param owner string

@description('Cost center tag value.')
param costCenter string

@description('Data-plane roles for the app identity on its own resource group (names from roleIds below).')
param appRoles appRoleName[] = ['Key Vault Secrets User']

@description('Resource types the landing zone may not contain (cost guard). Must include the vending baseline in policies/data/config.yaml.')
param deniedResourceTypes string[]

@description('Who gets budget alerts.')
param budgetContactEmails string[]

@description('First day of the budget period (yyyy-MM-01): the current month for a new budget (deploy-vending sets it).')
param budgetStartDate string

@description('Start of the GitHub OIDC subject (see infra/bootstrap).')
param githubSubjectPrefix string

@description('Resource group of the deploy identities.')
param identityResourceGroup string = 'rg-opsagent-identity'

@export()
type environmentSpec = {
  name: 'dev' | 'test' | 'prd'

  @description('Monthly budget in the billing currency.')
  @minValue(1)
  budget: int

  @description('VNet address space, a /24 from the vending pool. Leave out for no VNet.')
  addressPrefix: string?
}

@export()
type appRoleName =
  | 'Key Vault Secrets User'
  | 'Key Vault Crypto User'
  | 'AcrPull'
  | 'Monitoring Metrics Publisher'
  | 'Storage Blob Data Contributor'
  | 'Azure Service Bus Data Sender'
  | 'Azure Service Bus Data Receiver'

// Built-in role GUIDs. Every role here is on id-vend's delegable list (infra/bootstrap).
var roleIds = {
  'Key Vault Secrets User': '4633458b-17de-408a-b874-0445c86b69e6'
  'Key Vault Crypto User': '12338af0-0e69-4776-bea7-57ae8d297424'
  AcrPull: '7f951dda-4ed3-4680-a7ca-43fe172d538d'
  'Monitoring Metrics Publisher': '3913510d-42f4-4e42-8a64-420c390055eb'
  'Storage Blob Data Contributor': 'ba92f5b4-2d11-453d-a403-e96b0029c9fe'
  'Azure Service Bus Data Sender': '69a216fc-b8fb-44d8-bc22-1f3c2cd27a39'
  'Azure Service Bus Data Receiver': '4f6d3b9b-027b-4f4c-9142-0e5a2a2247e0'
}
var contributor = 'b24988ac-6180-42a0-ab88-20f7382dd24c'

var baseTags = { owner: owner, costCenter: costCenter, managedBy: 'bicep-vending' }
var envs = map(environments, e => {
  name: e.name
  rg: 'rg-${workloadName}-${e.name}'
  budget: e.budget
  addressPrefix: e.?addressPrefix ?? ''
  tags: union(baseTags, { workload: workloadName, environment: e.name })
})

module rgs 'br/public:avm/res/resources/resource-group:0.4.4' = [
  for e in envs: {
    name: 'vend-${workloadName}-${e.name}-rg'
    params: {
      name: e.rg
      location: location
      tags: e.tags
    }
  }
]

module envModules 'modules/environment.bicep' = [
  for (e, i) in envs: {
    name: 'vend-${workloadName}-${e.name}-env'
    scope: resourceGroup(e.rg)
    dependsOn: [rgs[i]]
    params: {
      workloadName: workloadName
      environmentName: e.name
      location: location
      tags: baseTags
      addressPrefix: e.addressPrefix
      appRoleIds: map(appRoles, r => roleIds[r])
      deniedResourceTypes: deniedResourceTypes
    }
  }
]

module deployIds 'br/public:avm/res/managed-identity/user-assigned-identity:0.6.0' = [
  for e in envs: {
    name: 'vend-${workloadName}-${e.name}-deploy-id'
    scope: resourceGroup(identityResourceGroup)
    params: {
      name: 'id-deploy-${workloadName}-${e.name}'
      location: location
      tags: e.tags
      federatedIdentityCredentials: [
        {
          name: 'github-${workloadName}-${e.name}'
          issuer: 'https://token.actions.githubusercontent.com'
          subject: '${githubSubjectPrefix}:environment:${workloadName}-${e.name}'
          audiences: ['api://AzureADTokenExchange']
        }
      ]
    }
  }
]

module deployContributor 'br/public:avm/res/authorization/role-assignment/rg-scope:0.1.1' = [
  for (e, i) in envs: {
    name: 'vend-${workloadName}-${e.name}-deploy-ra'
    scope: resourceGroup(e.rg)
    dependsOn: [rgs[i]]
    params: {
      principalId: deployIds[i].outputs.principalId
      principalType: 'ServicePrincipal'
      roleDefinitionIdOrName: contributor
      description: 'Deploy ${workloadName} to ${e.name} (own resource group only)'
    }
  }
]

module budgets 'br/public:avm/res/consumption/budget:0.3.8' = [
  for (e, i) in envs: {
    name: 'vend-${workloadName}-${e.name}-budget'
    dependsOn: [rgs[i]]
    params: {
      name: 'budget-${workloadName}-${e.name}'
      amount: e.budget
      category: 'Cost'
      resetPeriod: 'Monthly'
      startDate: budgetStartDate
      thresholds: [50, 80, 100]
      contactEmails: budgetContactEmails
      resourceGroupFilter: [e.rg]
      location: location
    }
  }
]

// Read by deploy-vending to wire each GitHub environment's AZURE_CLIENT_ID.
output environments array = [
  for (e, i) in envs: {
    name: e.name
    resourceGroup: e.rg
    githubEnvironment: '${workloadName}-${e.name}'
    deployClientId: deployIds[i].outputs.clientId
    appIdentityClientId: envModules[i].outputs.appIdentityClientId
    vnetResourceId: envModules[i].outputs.vnetResourceId
  }
]
