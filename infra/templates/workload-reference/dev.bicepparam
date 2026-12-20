using 'main.bicep'

param workloadName = 'example'
param environmentName = 'dev'
param location = readEnvironmentVariable('OPSAGENT_LOCATION', 'canadacentral')
param apiMinReplicas = 0
param apiMaxReplicas = 3
// Health model (M7): hm-<workload>-<env>, read by the vended id-<workload>-<env>-health.
param healthModelEnabled = true
param tags = {
  owner: readEnvironmentVariable('OPSAGENT_OWNER', 'TBD') // OPEN: POC team
  costCenter: readEnvironmentVariable('OPSAGENT_COST_CENTER', 'poc')
  managedBy: 'bicep-stack'
}
