using 'main.bicep'

// OPEN: sandbox monthly cap. 500 is a placeholder, not a recommendation.
param monthlyBudget = int(readEnvironmentVariable('OPSAGENT_SANDBOX_BUDGET', '500'))
param budgetContactEmails = split(readEnvironmentVariable('OPSAGENT_BUDGET_EMAILS', 'platform-team@example.com'), ',')
param budgetStartDate = readEnvironmentVariable('OPSAGENT_BUDGET_START', '2026-12-01')
param sandboxIdentityPrincipalId = readEnvironmentVariable('OPSAGENT_SBX_PRINCIPAL_ID', '00000000-0000-0000-0000-000000000000')
param agentIdentityPrincipalId = readEnvironmentVariable('OPSAGENT_AGENT_PRINCIPAL_ID', '00000000-0000-0000-0000-000000000000')
