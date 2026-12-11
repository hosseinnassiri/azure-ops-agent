using './main.bicep'

param workloadName = 'refdata'
param environmentName = 'test'
param location = 'canadacentral'
param logSkuName = 'PerGB2018'
param environmentSkuName = 'Consumption'
param apiSku = 'consumption 0.25 vCPU 0.5Gi 0-1 replicas'
param tags = {
  owner: 'TBD'
  costCenter: 'poc'
}
