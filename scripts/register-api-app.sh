#!/usr/bin/env bash
# Creates (or reuses) the Entra app registration that a workload API's built-in sign-in
# (Container Apps Easy Auth) validates tokens for, and prints its client ID for the
# workload's authClientId parameter. Run once per workload, signed in to the tenant with
# `az login`. Needs rights to create app registrations (default for members of the tenant).
#
#   scripts/register-api-app.sh refdata
#
# What it sets up: identifier URI api://<client id>, a delegated scope user_impersonation,
# Azure CLI pre-authorized for that scope (so `az account get-access-token --resource
# api://<client id>` works without a consent prompt), and the service principal.
set -euo pipefail
export MSYS_NO_PATHCONV=1

workload=${1:?usage: $0 <workload>}
name="${workload}-api"
azure_cli=04b07795-8ddb-461a-bbee-02f9e1bf7b46

app_id=$(az ad app list --display-name "$name" --query "[0].appId" -o tsv)
if [[ -z $app_id ]]; then
  app_id=$(az ad app create --display-name "$name" --sign-in-audience AzureADMyOrg --query appId -o tsv)
  echo "created app registration $name ($app_id)" >&2
else
  echo "app registration $name exists ($app_id)" >&2
fi
object_id=$(az ad app show --id "$app_id" --query id -o tsv)

scope_id=$(az ad app show --id "$app_id" \
  --query "api.oauth2PermissionScopes[?value=='user_impersonation'].id | [0]" -o tsv)
if [[ -z $scope_id ]]; then
  scope_id=$(python3 -c 'import uuid; print(uuid.uuid4())' 2>/dev/null || cat /proc/sys/kernel/random/uuid)
  az rest --method PATCH --uri "https://graph.microsoft.com/v1.0/applications/$object_id" \
    --headers Content-Type=application/json --body "{
      \"identifierUris\": [\"api://$app_id\"],
      \"api\": {
        \"requestedAccessTokenVersion\": 2,
        \"oauth2PermissionScopes\": [{
          \"id\": \"$scope_id\", \"value\": \"user_impersonation\", \"type\": \"User\",
          \"isEnabled\": true,
          \"adminConsentDisplayName\": \"Access $name\",
          \"adminConsentDescription\": \"Call the $workload API as the signed-in user.\",
          \"userConsentDisplayName\": \"Access $name\",
          \"userConsentDescription\": \"Call the $workload API as you.\"
        }]
      }
    }" >/dev/null
  az rest --method PATCH --uri "https://graph.microsoft.com/v1.0/applications/$object_id" \
    --headers Content-Type=application/json --body "{
      \"api\": {\"preAuthorizedApplications\": [
        {\"appId\": \"$azure_cli\", \"delegatedPermissionIds\": [\"$scope_id\"]}
      ]}
    }" >/dev/null
  echo "added scope api://$app_id/user_impersonation, pre-authorized Azure CLI" >&2
fi

az ad sp show --id "$app_id" >/dev/null 2>&1 || az ad sp create --id "$app_id" >/dev/null

echo "$app_id"
