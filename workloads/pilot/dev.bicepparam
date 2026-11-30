using 'main.bicep'

param workloadName = 'pilot' // OPEN: pilot workload name
param environmentName = 'dev'
param location = readEnvironmentVariable('OPSAGENT_LOCATION', 'swedencentral') // OPEN: region
param tags = {
  owner: 'TBD' // OPEN: POC team
  costCenter: 'TBD'
  managedBy: 'bicep-stack'
}
