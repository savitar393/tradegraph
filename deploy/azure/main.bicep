targetScope = 'resourceGroup'

param imageTag string
param location string
param registryName string = 'tgrafahdev'
param storageAccountName string = 'tgrafahdevea'
@description('Use the bound www certificate resource ID. Pass an empty string only for the first deployment.')
param certificateId string

resource environment 'Microsoft.App/managedEnvironments@2025-01-01' existing = {
  name: 'cae-tradegraph-prod'
}
resource registry 'Microsoft.ContainerRegistry/registries@2023-07-01' existing = {
  name: registryName
}
resource identity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = {
  name: 'id-tradegraph'
}
resource account 'Microsoft.Storage/storageAccounts@2023-05-01' = {
  name: storageAccountName
  location: location
  kind: 'StorageV2'
  sku: { name: 'Standard_LRS' }
  properties: {
    supportsHttpsTrafficOnly: true
    minimumTlsVersion: 'TLS1_2'
    allowBlobPublicAccess: false
  }
}
resource share 'Microsoft.Storage/storageAccounts/fileServices/shares@2023-05-01' = {
  name: '${account.name}/default/tradegraph'
  properties: { shareQuota: 5 }
  dependsOn: [account]
}
resource data 'Microsoft.App/managedEnvironments/storages@2025-01-01' = {
  parent: environment
  name: 'tradegraph-data'
  dependsOn: [share]
  properties: {
    azureFile: {
      accountName: account.name
      accountKey: account.listKeys().keys[0].value
      shareName: 'tradegraph'
      accessMode: 'ReadWrite'
    }
  }
}

resource app 'Microsoft.App/containerApps@2025-01-01' = {
  name: 'tradegraph'
  location: location
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${identity.id}': {}
    }
  }
  properties: {
    environmentId: environment.id
    configuration: {
      activeRevisionsMode: 'Single'
      registries: [
        {
          server: registry.properties.loginServer
          identity: identity.id
        }
      ]
      ingress: {
        external: true
        targetPort: 8000
        allowInsecure: false
        transport: 'auto'
        customDomains: empty(certificateId) ? [] : [
          {
            name: 'www.rafah-dev.com'
            bindingType: 'SniEnabled'
            certificateId: certificateId
          }
        ]
      }
    }
    template: {
      containers: [
        {
          name: 'tradegraph'
          image: '${registry.properties.loginServer}/tradegraph:${imageTag}'
          resources: {
            cpu: 2
            memory: '4Gi'
          }
          env: [
            { name: 'TRADEGRAPH_PUBLIC', value: 'true' }
            { name: 'TRADEGRAPH_CASE_DB_PATH', value: '/data/cases.db' }
            { name: 'JAVA_TOOL_OPTIONS', value: '-Xmx2g' }
          ]
          volumeMounts: [
            { volumeName: 'data', mountPath: '/data' }
          ]
          probes: [
            {
              type: 'Startup'
              httpGet: { path: '/api/v1/ready', port: 8000 }
              periodSeconds: 5
              failureThreshold: 36
              timeoutSeconds: 4
            }
            {
              type: 'Readiness'
              httpGet: { path: '/api/v1/ready', port: 8000 }
              periodSeconds: 10
              timeoutSeconds: 5
            }
          ]
        }
      ]
      volumes: [
        {
          name: 'data'
          storageType: 'AzureFile'
          storageName: data.name
          // SQLite coordinates local locks in the single replica. SMB byte-range locks prevent startup.
          mountOptions: 'uid=1000,gid=1000,dir_mode=0700,file_mode=0600,nobrl,cache=strict'
        }
      ]
      // One writer for the SQLite file, with no running replica while idle.
      scale: {
        minReplicas: 0
        maxReplicas: 1
      }
    }
  }
  dependsOn: [data]
}

output hostname string = app.properties.configuration.ingress.fqdn
output verificationId string = app.properties.customDomainVerificationId
