using 'main.bicep'

param location = readEnvironmentVariable('OPSAGENT_LOCATION', 'canadacentral')
param githubRepository = 'hosseinnassiri/azure-ops-agent'
param githubSubjectPrefix = readEnvironmentVariable('OPSAGENT_GITHUB_SUBJECT_PREFIX', 'repo:hosseinnassiri@18518616/azure-ops-agent@1478202621')
param workloads = [
  { name: 'refapi', environments: ['dev', 'test', 'prod'] }
]
param agentPrincipalId = readEnvironmentVariable('OPSAGENT_AGENT_PRINCIPAL_ID', '')
param adminPrincipalId = readEnvironmentVariable('OPSAGENT_ADMIN_PRINCIPAL_ID', '')
param tags = {
  owner: readEnvironmentVariable('OPSAGENT_OWNER', 'TBD') // OPEN: POC team
  costCenter: readEnvironmentVariable('OPSAGENT_COST_CENTER', 'poc')
  managedBy: 'bicep-bootstrap'
}
