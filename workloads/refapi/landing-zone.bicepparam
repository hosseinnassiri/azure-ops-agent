// refapi's landing zone (vending, M4): resource groups, identities, roles, budgets and the
// cost guard for dev, test and prod. Deployed by deploy-vending as stk-lz-refapi.
// Created by infra/bootstrap before M4; the names are unchanged, so vending adopts them.
using '../../infra/vending/main.bicep'

param workloadName = 'refapi'
param environments = [
  { name: 'dev', budget: 20 } // PostgreSQL B1ms runs in dev only (~15-19 a month)
  { name: 'test', budget: 3 }
  { name: 'prod', budget: 3 }
]
param appRoles = ['Key Vault Secrets User']
param deniedResourceTypes = [
  'microsoft.compute/virtualmachines'
  'microsoft.compute/virtualmachinescalesets'
  'microsoft.containerservice/managedclusters'
  'microsoft.network/azurefirewalls'
  'microsoft.network/applicationgateways'
  'microsoft.network/virtualnetworkgateways'
  'microsoft.network/natgateways'
  'microsoft.network/bastionhosts'
]
param location = readEnvironmentVariable('OPSAGENT_LOCATION', 'canadacentral')
param owner = readEnvironmentVariable('OPSAGENT_OWNER', 'TBD') // OPEN: POC team
param costCenter = readEnvironmentVariable('OPSAGENT_COST_CENTER', 'poc')
param budgetContactEmails = split(readEnvironmentVariable('OPSAGENT_BUDGET_EMAILS', 'owner@example.com'), ',')
param budgetStartDate = readEnvironmentVariable('OPSAGENT_BUDGET_START', '2026-12-01')
param githubSubjectPrefix = readEnvironmentVariable('OPSAGENT_GITHUB_SUBJECT_PREFIX', 'repo:hosseinnassiri@18518616/azure-ops-agent@1478202621')
