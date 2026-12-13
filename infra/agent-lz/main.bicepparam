using 'main.bicep'

param location = readEnvironmentVariable('OPSAGENT_LOCATION', 'canadacentral')
param logDailyQuotaGb = '0.1'

// OPEN: models per role. Global Standard is pay per token (no fixed cost); capacity is in
// thousands of tokens per minute. All three are Global Standard in Canada Central
// (checked 2026-12-05 on Microsoft Learn, "Region availability for Foundry Models").
param modelDeployments = [
  {
    name: 'gpt-5.4'
    model: { format: 'OpenAI', name: 'gpt-5.4', version: '2026-03-05' }
    sku: { name: 'GlobalStandard', capacity: 50 }
    versionUpgradeOption: 'NoAutoUpgrade'
  }
  {
    name: 'gpt-5.4-mini'
    model: { format: 'OpenAI', name: 'gpt-5.4-mini', version: '2026-03-17' }
    sku: { name: 'GlobalStandard', capacity: 100 }
    versionUpgradeOption: 'NoAutoUpgrade'
  }
  {
    name: 'text-embedding-3-small'
    model: { format: 'OpenAI', name: 'text-embedding-3-small', version: '1' }
    sku: { name: 'GlobalStandard', capacity: 100 }
    versionUpgradeOption: 'NoAutoUpgrade'
  }
]

// M8 agent in Azure. Turn on after the bootstrap made id-opsagent and
// scripts/agent-azure-secrets.sh wrote the Neo4j secrets (docs/backlog.md, M8 rollout).
param agentHosting = false
// GitHub App opsagent-bot (settings page: App ID; installation: the number in its URL).
param githubAppId = ''
param githubAppInstallationId = ''

param tags = {
  owner: readEnvironmentVariable('OPSAGENT_OWNER', 'TBD') // OPEN: POC team
  costCenter: readEnvironmentVariable('OPSAGENT_COST_CENTER', 'poc')
  managedBy: 'bicep-stack'
}
