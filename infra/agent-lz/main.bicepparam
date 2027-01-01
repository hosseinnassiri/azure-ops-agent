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
    // 200K tokens a minute (was 50K): a build run's late calls carry ~50K tokens of context,
    // so at 50K every retry 429'd (docjobs build, 2026-12-13). No fixed cost; spend is capped
    // by the per-run and monthly token budgets (PR 91).
    sku: { name: 'GlobalStandard', capacity: 200 }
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

// M8 agent in Azure, on since 2026-12-14 (bootstrap made id-opsagent and
// scripts/agent-azure-secrets.sh wrote the Neo4j secrets and the App key; docs/backlog.md M8).
param agentHosting = true
// GitHub App opsagent-bot (settings page: App ID; installation: the number in its URL).
param githubAppId = '6203168'
param githubAppInstallationId = '192593715'
// Monthly model-spend cap (CAD) for the Azure jobs. Was 8 in December (aramis, 2026-12-19),
// back to the default 15 from January.
param monthlyModelCost = '15'
// Jobs paused 2026-12-25 to stop December spend (aramis); set false in January with
// monthlyModelCost back to '15'. Pausing keeps the jobs; alert triage and drift checks stop.
param jobsPaused = true
// M10 slice 1 durable run state (Cosmos DB serverless, decided 2026-12-19). Off until January:
// December's credit is spent. Turning it on deploys the account; docs/backlog.md M10.
param agentState = false
// M10 slice 3b webhook receiver. Needs the Key Vault secret github-webhook-secret
// (scripts/agent-azure-secrets.sh) and the opsagent-hooks package set to public.
param agentHooks = false

param tags = {
  owner: readEnvironmentVariable('OPSAGENT_OWNER', 'TBD') // OPEN: POC team
  costCenter: readEnvironmentVariable('OPSAGENT_COST_CENTER', 'poc')
  managedBy: 'bicep-stack'
}
