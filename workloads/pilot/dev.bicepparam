using 'main.bicep'

param workloadName = 'refapi'
param environmentName = 'dev'
param location = readEnvironmentVariable('OPSAGENT_LOCATION', 'canadacentral')
param vnetAddressPrefix = readEnvironmentVariable('REFAPI_VNET_PREFIX', '10.251.0.0/23') // OPEN: IPAM from the platform team
param hubVirtualNetworkResourceId = readEnvironmentVariable('OPSAGENT_HUB_VNET_ID', '')
param apiMaxReplicas = 2
param tags = {
  owner: readEnvironmentVariable('OPSAGENT_OWNER', 'TBD') // OPEN: POC team
  costCenter: readEnvironmentVariable('OPSAGENT_COST_CENTER', 'TBD')
  managedBy: 'bicep-stack'
}
