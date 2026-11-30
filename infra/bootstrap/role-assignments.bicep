// Grants subscription-scope roles to a deploy or agent identity. Run once per target
// subscription by a human admin (scripts/bootstrap-azure.sh).
//
// Typical use (see scripts/bootstrap-azure.sh):
//   agent LZ + sandbox subs  -> id-deploy-opsagent: Contributor, Role Based Access Control Administrator
//   pilot dev sub            -> id-deploy-dev: Contributor, Role Based Access Control Administrator
//   pilot dev/test/prod subs -> id-opsagent: Reader, Monitoring Reader (43d0d8ad-25c7-4714-9337-8ba259a9fe05)
//
// The AVM module resolves only Owner, Contributor, Reader, User Access Administrator and
// Role Based Access Control Administrator by name. Pass any other role as its GUID.
targetScope = 'subscription'

metadata name = 'Ops Agent role assignments'
metadata description = 'Subscription-scope role assignments for one principal.'

param principalId string

@description('Role names (see above) or role definition GUIDs.')
param roles array

param purpose string

module assignments 'br/public:avm/res/authorization/role-assignment/sub-scope:0.1.1' = [
  for role in roles: {
    params: {
      principalId: principalId
      principalType: 'ServicePrincipal'
      roleDefinitionIdOrName: role
      description: purpose
    }
  }
]
