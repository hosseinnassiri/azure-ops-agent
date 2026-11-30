using 'main.bicep'

param workloadName = 'pilot' // OPEN: pilot workload name
param environmentName = 'test'
param location = readEnvironmentVariable('OPSAGENT_LOCATION', 'swedencentral') // OPEN: region
param tags = {
  owner: 'TBD' // OPEN: POC team
  costCenter: 'TBD'
  managedBy: 'bicep-stack'
}
