using 'identities.bicep'

param location = readEnvironmentVariable('OPSAGENT_LOCATION', 'swedencentral') // OPEN: region
param githubRepository = 'hosseinnassiri/azure-ops-agent'
param workloadEnvironments = ['dev']
param tags = {
  workload: 'opsagent'
  environment: 'poc'
  owner: readEnvironmentVariable('OPSAGENT_OWNER', 'TBD')
  costCenter: readEnvironmentVariable('OPSAGENT_COST_CENTER', 'TBD')
  managedBy: 'bicep-bootstrap'
}
