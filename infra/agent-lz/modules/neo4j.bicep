// Neo4j Community Edition on Container Apps (POC). Single replica on an NFS share.
// Move to Neo4j Enterprise on AKS for production (see architecture doc).
metadata name = 'Neo4j Community'
metadata description = 'Estate knowledge graph and episodic memory store for the POC.'

param location string
param tags object
param environmentResourceId string
param identityResourceId string
param keyVaultUri string
param image string
param storageName string

module app 'br/public:avm/res/app/container-app:0.23.1' = {
  params: {
    name: 'ca-neo4j'
    location: location
    tags: tags
    environmentResourceId: environmentResourceId
    workloadProfileName: 'Consumption'
    managedIdentities: { userAssignedResourceIds: [identityResourceId] }
    ingressExternal: false
    ingressTransport: 'tcp'
    ingressTargetPort: 7687
    exposedPort: 7687
    additionalPortMappings: [
      { external: false, targetPort: 7474, exposedPort: 7474 }
    ]
    scaleSettings: { minReplicas: 1, maxReplicas: 1 }
    secrets: [
      { name: 'neo4j-auth', keyVaultUrl: '${keyVaultUri}secrets/neo4j-auth', identity: identityResourceId }
    ]
    volumes: [
      { name: 'data', storageType: 'NfsAzureFile', storageName: storageName }
    ]
    containers: [
      {
        name: 'neo4j'
        image: image
        resources: { cpu: json('2.0'), memory: '4Gi' }
        env: [
          { name: 'NEO4J_AUTH', secretRef: 'neo4j-auth' }
          { name: 'NEO4J_PLUGINS', value: '["apoc"]' }
          { name: 'NEO4J_server_memory_heap_max__size', value: '2G' }
          { name: 'NEO4J_server_memory_pagecache_size', value: '1G' }
        ]
        volumeMounts: [{ volumeName: 'data', mountPath: '/data' }]
        probes: [
          {
            type: 'Readiness'
            tcpSocket: { port: 7687 }
            initialDelaySeconds: 20
            periodSeconds: 10
          }
        ]
      }
    ]
  }
}

output boltUri string = 'bolt://ca-neo4j:7687'
output resourceId string = app.outputs.resourceId
