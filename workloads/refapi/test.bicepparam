using 'main.bicep'

param workloadName = 'refapi'
param environmentName = 'test'
param location = readEnvironmentVariable('OPSAGENT_LOCATION', 'canadacentral')
param apiMinReplicas = 0
param apiMaxReplicas = 2
param tags = {
  owner: readEnvironmentVariable('OPSAGENT_OWNER', 'TBD') // OPEN: POC team
  costCenter: readEnvironmentVariable('OPSAGENT_COST_CENTER', 'poc')
  managedBy: 'bicep-stack'
}
