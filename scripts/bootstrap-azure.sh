#!/usr/bin/env bash
# One-time Azure bootstrap, run by a human with Owner (or UAA + Contributor) on the
# subscriptions involved. Creates the GitHub OIDC deploy identities and their role
# assignments, then prints the GitHub variables to set. Safe to re-run.
#
# Required env:
#   OPSAGENT_LOCATION            region (OPEN decision)
#   AGENT_LZ_SUBSCRIPTION_ID     subscription for the agent landing zone (+ identities)
#   SANDBOX_SUBSCRIPTION_ID      dedicated sandbox subscription
#   PILOT_DEV_SUBSCRIPTION_ID    pilot workload dev subscription
set -euo pipefail
cd "$(dirname "$0")/.."

: "${OPSAGENT_LOCATION:?}" "${AGENT_LZ_SUBSCRIPTION_ID:?}" "${SANDBOX_SUBSCRIPTION_ID:?}" "${PILOT_DEV_SUBSCRIPTION_ID:?}"

echo "== identities (in $AGENT_LZ_SUBSCRIPTION_ID)"
az account set --subscription "$AGENT_LZ_SUBSCRIPTION_ID"
ids=$(az deployment sub create --location "$OPSAGENT_LOCATION" --name opsagent-bootstrap-identities \
  --template-file infra/bootstrap/identities.bicep --parameters infra/bootstrap/identities.bicepparam \
  --query properties.outputs.identities.value -o json)

pid() { jq -r --arg n "$1" '.[] | select(.name == $n) | .principalId' <<<"$ids"; }
cid() { jq -r --arg n "$1" '.[] | select(.name == $n) | .clientId' <<<"$ids"; }

assign() { # subscription principalId purpose roles...
  local sub=$1 principal=$2 purpose=$3; shift 3
  local roles; roles=$(printf '%s\n' "$@" | jq -R . | jq -s -c .)
  az account set --subscription "$sub"
  az deployment sub create --location "$OPSAGENT_LOCATION" \
    --name "opsagent-ra-$(echo "$principal$purpose" | sha1sum | cut -c1-8)" \
    --template-file infra/bootstrap/role-assignments.bicep \
    --parameters principalId="$principal" purpose="$purpose" roles="$roles" --output none
}

echo "== role assignments"
for sub in "$AGENT_LZ_SUBSCRIPTION_ID" "$SANDBOX_SUBSCRIPTION_ID"; do
  assign "$sub" "$(pid id-deploy-opsagent)" "Deploy Ops Agent LZ and sandbox guardrails" \
    Contributor "Role Based Access Control Administrator"
done
assign "$PILOT_DEV_SUBSCRIPTION_ID" "$(pid id-deploy-dev)" "Deploy pilot workload to dev" \
  Contributor "Role Based Access Control Administrator"

tenant=$(az account show --query tenantId -o tsv)
cat <<OUT

Bootstrap done. Set these GitHub environment variables (scripts/bootstrap-github.sh can do it):

  environment "opsagent":
    AZURE_CLIENT_ID=$(cid id-deploy-opsagent)
    AZURE_TENANT_ID=$tenant
    AZURE_SUBSCRIPTION_ID=$AGENT_LZ_SUBSCRIPTION_ID
    OPSAGENT_SANDBOX_SUBSCRIPTION_ID=$SANDBOX_SUBSCRIPTION_ID
  environment "dev":
    AZURE_CLIENT_ID=$(cid id-deploy-dev)
    AZURE_TENANT_ID=$tenant
    AZURE_SUBSCRIPTION_ID=$PILOT_DEV_SUBSCRIPTION_ID

After the first agent-lz deploy, give id-opsagent read access to the pilot subscriptions:
  for each pilot subscription: role-assignments.bicep with roles
  ["Reader", "43d0d8ad-25c7-4714-9337-8ba259a9fe05"]  (Monitoring Reader)
OUT
