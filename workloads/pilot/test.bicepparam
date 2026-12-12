using 'main.bicep'

param workloadName = 'pilot'
param environmentName = 'test'
param location = readEnvironmentVariable('OPSAGENT_LOCATION', 'canadacentral')
// PostgreSQL costs ~15-19 USD a month per server; dev only on the 50 USD POC credit.
param databaseEnabled = false
param apiMinReplicas = 0
param apiMaxReplicas = 3
// Health model (M7): hm-pilot-<env>, read by the vended id-pilot-<env>-health.
param healthModelEnabled = true
param tags = {
  owner: readEnvironmentVariable('OPSAGENT_OWNER', 'TBD') // OPEN: POC team
  costCenter: readEnvironmentVariable('OPSAGENT_COST_CENTER', 'poc')
  managedBy: 'bicep-stack'
}
