// Self-hosted Langfuse for the POC: web, worker, ClickHouse and Redis on Container Apps,
// Postgres on the shared Flexible Server, events and media in a blob container.
// All internal to the VNet. Keep tracing behind the opsagent_core Tracer interface so
// moving to self-hosted LangSmith later is a config change.
metadata name = 'Langfuse'
metadata description = 'Tracing, datasets and evals for Ops Agent, kept in the tenant.'

param location string
param tags object
param environmentResourceId string
param environmentDefaultDomain string
param identityResourceId string
param keyVaultUri string
param images object
param clickhouseStorageName string

func kvSecret(name string, vaultUri string, identity string) object => {
  name: name
  keyVaultUrl: '${vaultUri}secrets/${name}'
  identity: identity
}

module clickhouse 'br/public:avm/res/app/container-app:0.23.1' = {
  params: {
    name: 'ca-langfuse-clickhouse'
    location: location
    tags: tags
    environmentResourceId: environmentResourceId
    workloadProfileName: 'Consumption'
    managedIdentities: { userAssignedResourceIds: [identityResourceId] }
    ingressExternal: false
    ingressTransport: 'tcp'
    ingressTargetPort: 8123
    exposedPort: 8123
    additionalPortMappings: [{ external: false, targetPort: 9000, exposedPort: 9000 }]
    scaleSettings: { minReplicas: 1, maxReplicas: 1 }
    secrets: [kvSecret('clickhouse-password', keyVaultUri, identityResourceId)]
    volumes: [{ name: 'data', storageType: 'NfsAzureFile', storageName: clickhouseStorageName }]
    containers: [
      {
        name: 'clickhouse'
        image: images.clickhouse
        resources: { cpu: json('2.0'), memory: '4Gi' }
        env: [
          { name: 'CLICKHOUSE_DB', value: 'default' }
          { name: 'CLICKHOUSE_USER', value: 'clickhouse' }
          { name: 'CLICKHOUSE_PASSWORD', secretRef: 'clickhouse-password' }
        ]
        volumeMounts: [{ volumeName: 'data', mountPath: '/var/lib/clickhouse' }]
      }
    ]
  }
}

module redis 'br/public:avm/res/app/container-app:0.23.1' = {
  params: {
    name: 'ca-langfuse-redis'
    location: location
    tags: tags
    environmentResourceId: environmentResourceId
    workloadProfileName: 'Consumption'
    managedIdentities: { userAssignedResourceIds: [identityResourceId] }
    ingressExternal: false
    ingressTransport: 'tcp'
    ingressTargetPort: 6379
    exposedPort: 6379
    scaleSettings: { minReplicas: 1, maxReplicas: 1 }
    secrets: [kvSecret('redis-password', keyVaultUri, identityResourceId)]
    containers: [
      {
        name: 'redis'
        image: images.redis
        resources: { cpu: json('0.5'), memory: '1Gi' }
        command: ['/bin/sh', '-c', 'exec redis-server --requirepass "$REDIS_AUTH" --maxmemory-policy noeviction']
        env: [{ name: 'REDIS_AUTH', secretRef: 'redis-password' }]
      }
    ]
  }
}

var sharedEnv = [
  { name: 'NEXTAUTH_URL', value: 'https://ca-langfuse-web.${environmentDefaultDomain}' }
  { name: 'DATABASE_URL', secretRef: 'langfuse-database-url' }
  { name: 'SALT', secretRef: 'langfuse-salt' }
  { name: 'ENCRYPTION_KEY', secretRef: 'langfuse-encryption-key' }
  { name: 'TELEMETRY_ENABLED', value: 'false' }
  { name: 'CLICKHOUSE_MIGRATION_URL', value: 'clickhouse://ca-langfuse-clickhouse:9000' }
  { name: 'CLICKHOUSE_URL', value: 'http://ca-langfuse-clickhouse:8123' }
  { name: 'CLICKHOUSE_USER', value: 'clickhouse' }
  { name: 'CLICKHOUSE_PASSWORD', secretRef: 'clickhouse-password' }
  { name: 'CLICKHOUSE_CLUSTER_ENABLED', value: 'false' }
  { name: 'REDIS_HOST', value: 'ca-langfuse-redis' }
  { name: 'REDIS_PORT', value: '6379' }
  { name: 'REDIS_AUTH', secretRef: 'redis-password' }
  // TODO(M2): switch event and media upload to Azure Blob (LANGFUSE_USE_AZURE_BLOB) with a
  // private blob endpoint. Until then Langfuse keeps events in ClickHouse only.
]

var sharedSecrets = [
  kvSecret('langfuse-database-url', keyVaultUri, identityResourceId)
  kvSecret('langfuse-salt', keyVaultUri, identityResourceId)
  kvSecret('langfuse-encryption-key', keyVaultUri, identityResourceId)
  kvSecret('clickhouse-password', keyVaultUri, identityResourceId)
  kvSecret('redis-password', keyVaultUri, identityResourceId)
]

module worker 'br/public:avm/res/app/container-app:0.23.1' = {
  params: {
    name: 'ca-langfuse-worker'
    location: location
    tags: tags
    environmentResourceId: environmentResourceId
    workloadProfileName: 'Consumption'
    managedIdentities: { userAssignedResourceIds: [identityResourceId] }
    disableIngress: true
    scaleSettings: { minReplicas: 1, maxReplicas: 2 }
    secrets: sharedSecrets
    containers: [
      {
        name: 'worker'
        image: images.langfuseWorker
        resources: { cpu: json('1.0'), memory: '2Gi' }
        env: sharedEnv
      }
    ]
  }
  dependsOn: [clickhouse, redis]
}

module web 'br/public:avm/res/app/container-app:0.23.1' = {
  params: {
    name: 'ca-langfuse-web'
    location: location
    tags: tags
    environmentResourceId: environmentResourceId
    workloadProfileName: 'Consumption'
    managedIdentities: { userAssignedResourceIds: [identityResourceId] }
    ingressExternal: true // "external" to the internal environment = reachable on the VNet only
    ingressTargetPort: 3000
    scaleSettings: { minReplicas: 1, maxReplicas: 2 }
    secrets: concat(sharedSecrets, [kvSecret('langfuse-nextauth-secret', keyVaultUri, identityResourceId)])
    containers: [
      {
        name: 'web'
        image: images.langfuseWeb
        resources: { cpu: json('1.0'), memory: '2Gi' }
        env: concat(sharedEnv, [{ name: 'NEXTAUTH_SECRET', secretRef: 'langfuse-nextauth-secret' }])
        probes: [
          {
            type: 'Readiness'
            httpGet: { path: '/api/public/health', port: 3000 }
            initialDelaySeconds: 20
            periodSeconds: 10
          }
        ]
      }
    ]
  }
  dependsOn: [worker]
}

output url string = 'https://${web.outputs.fqdn}'
