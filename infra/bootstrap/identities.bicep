// One-time bootstrap, run by a human admin (scripts/bootstrap-azure.sh): the GitHub Actions
// deploy identities with OIDC federated credentials. No client secrets anywhere.
//
// - id-deploy-opsagent: deploys infra/agent-lz and infra/sandbox (GitHub environment "opsagent")
// - id-deploy-<env>:    deploys workloads/<pilot> to one environment (GitHub environment "<env>")
//
// Role assignments on the target subscriptions are made by role-assignments.bicep, once per
// subscription, because a deployment can only assign roles in its own subscription.
targetScope = 'subscription'

metadata name = 'Ops Agent deploy identities'
metadata description = 'User-assigned identities with GitHub OIDC federated credentials.'

@description('Region for the identity resource group.')
param location string

@description('GitHub owner/repo whose workflows may use these identities.')
param githubRepository string

@description('Workload environments that get their own deploy identity. POC: dev only.')
param workloadEnvironments array = ['dev']

param tags object

var rgName = 'rg-opsagent-identity'

module rg 'br/public:avm/res/resources/resource-group:0.4.4' = {
  params: {
    name: rgName
    location: location
    tags: tags
  }
}

var deployers = concat(
  [{ name: 'id-deploy-opsagent', githubEnvironment: 'opsagent' }],
  map(workloadEnvironments, e => { name: 'id-deploy-${e}', githubEnvironment: e })
)

module ids 'br/public:avm/res/managed-identity/user-assigned-identity:0.6.0' = [
  for d in deployers: {
    scope: resourceGroup(rgName)
    dependsOn: [rg]
    params: {
      name: d.name
      location: location
      tags: tags
      federatedIdentityCredentials: [
        {
          name: 'github-${d.githubEnvironment}'
          issuer: 'https://token.actions.githubusercontent.com'
          subject: 'repo:${githubRepository}:environment:${d.githubEnvironment}'
          audiences: ['api://AzureADTokenExchange']
        }
      ]
    }
  }
]

output identities array = [
  for (d, i) in deployers: {
    name: d.name
    githubEnvironment: d.githubEnvironment
    clientId: ids[i].outputs.clientId
    principalId: ids[i].outputs.principalId
  }
]
