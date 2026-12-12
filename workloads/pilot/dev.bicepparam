using 'main.bicep'

param workloadName = 'pilot'
param environmentName = 'dev'
param location = readEnvironmentVariable('OPSAGENT_LOCATION', 'canadacentral')
param apiMinReplicas = 0
param apiMaxReplicas = 3
// Health model (M7): hm-pilot-<env>, read by the vended id-pilot-<env>-health.
param healthModelEnabled = true
param tags = {
  owner: readEnvironmentVariable('OPSAGENT_OWNER', 'TBD') // OPEN: POC team
  costCenter: readEnvironmentVariable('OPSAGENT_COST_CENTER', 'poc')
  managedBy: 'bicep-stack'
}
