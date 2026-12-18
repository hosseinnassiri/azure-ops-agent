using './main.bicep'

param workloadName = 'refdata'
param environmentName = 'prd'
param location = 'canadacentral'
param logSkuName = 'PerGB2018'
param environmentSkuName = 'Consumption'
param authClientId = 'bcbf8be0-517f-4e36-9bf4-7a8d08544000'
param customDomainName = 'refdata.duckdns.org'
param customDomainBound = true
param apiSku = 'consumption 0.25 vCPU 0.5Gi 0-1 replicas'
param tags = {
  owner: 'TBD'
  costCenter: 'poc'
}
