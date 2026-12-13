using '../../infra/vending/main.bicep'

param workloadName = 'docjobs'
param environments = [
  { name: 'dev', budget: 3 }
  { name: 'test', budget: 2 }
  { name: 'prd', budget: 2 }
]
param appRoles = [
  'Azure Service Bus Data Sender'
  'Azure Service Bus Data Receiver'
]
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
param owner = readEnvironmentVariable('OPSAGENT_OWNER', 'TBD')
param costCenter = readEnvironmentVariable('OPSAGENT_COST_CENTER', 'poc')
param budgetContactEmails = split(readEnvironmentVariable('OPSAGENT_BUDGET_EMAILS', 'owner@example.com'), ',')
param budgetStartDate = readEnvironmentVariable('OPSAGENT_BUDGET_START', '2026-12-01')
param githubSubjectPrefix = readEnvironmentVariable('OPSAGENT_GITHUB_SUBJECT_PREFIX', 'repo:hosseinnassiri@18518616/azure-ops-agent@1478202621')
