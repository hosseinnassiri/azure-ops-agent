// PLACEHOLDER pilot workload. Replace with the chosen pilot (OPEN DECISION) in week 1.
// Shape to keep: subscription scope, one stack per environment, AVM modules only,
// environment values in <env>.bicepparam.
targetScope = 'subscription'

metadata name = 'Pilot workload (placeholder)'
metadata description = 'Resource group, identity and private Key Vault to exercise the stack flow.'

@description('Workload name, used in resource names and the workload tag.')
param workloadName string

@allowed(['dev', 'test', 'prod'])
param environmentName string

@description('OPEN DECISION: region.')
param location string

@description('Required tags. workload and environment are added from the parameters.')
param tags object

var allTags = union(tags, { workload: workloadName, environment: environmentName })
var rgName = 'rg-${workloadName}-${environmentName}'
var suffix = take(uniqueString(subscription().id, workloadName, environmentName), 6)

module rg 'br/public:avm/res/resources/resource-group:0.4.4' = {
  params: {
    name: rgName
    location: location
    tags: allTags
  }
}

module appId 'br/public:avm/res/managed-identity/user-assigned-identity:0.6.0' = {
  scope: resourceGroup(rgName)
  dependsOn: [rg]
  params: {
    name: 'id-${workloadName}-${environmentName}'
    location: location
    tags: allTags
  }
}

module kv 'br/public:avm/res/key-vault/vault:0.15.0' = {
  scope: resourceGroup(rgName)
  dependsOn: [rg]
  params: {
    name: 'kv-${workloadName}-${environmentName}-${suffix}'
    location: location
    tags: allTags
    enableRbacAuthorization: true
    enablePurgeProtection: environmentName == 'prod'
    softDeleteRetentionInDays: 7
    publicNetworkAccess: 'Disabled'
    networkAcls: { bypass: 'AzureServices', defaultAction: 'Deny' }
    roleAssignments: [
      {
        principalId: appId.outputs.principalId
        principalType: 'ServicePrincipal'
        roleDefinitionIdOrName: 'Key Vault Secrets User'
      }
    ]
  }
}

output resourceGroupName string = rgName
output keyVaultName string = kv.outputs.name
