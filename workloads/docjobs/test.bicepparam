using './main.bicep'

param workloadName = 'docjobs'
param environmentName = 'test'
param location = 'canadacentral'
param logSkuName = 'PerGB2018'
param environmentSkuName = 'Consumption'
param serviceBusSkuName = 'Basic'
param apiSku = 'consumption 0.25 vCPU, 0.5 GiB, 0-1 replicas'
param workerSku = 'consumption 0.25 vCPU, 0.5 GiB, 0-1 replicas'
param healthModelEnabled = true
param tags = {
  owner: 'TBD'
  costCenter: 'poc'
}
