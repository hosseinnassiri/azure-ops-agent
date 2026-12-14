#!/usr/bin/env bash
# One-time Azure bootstrap for the single POC subscription. Run by the subscription Owner,
# signed in with `az login`. Safe to re-run.
#
#  1. Creates the agent's app registration sp-opsagent-local with a certificate (no secret),
#     so the agent can sign in from your machine. The certificate (private key included) is
#     written to local/secrets/ and never leaves your machine.
#  2. Deploys infra/bootstrap: resource groups, deploy identities with GitHub OIDC, and all
#     role assignments (including id-vend's constrained RBAC Administrator).
#  3. Prints the GitHub variables to set (scripts/bootstrap-github.sh sets them).
#
# Env: AZURE_SUBSCRIPTION_ID (required), OPSAGENT_LOCATION (default canadacentral),
#      OPSAGENT_OWNER (tag value, default your UPN).
set -euo pipefail
cd "$(dirname "$0")/.."

for tool in az jq; do
  command -v "$tool" >/dev/null || { echo "missing $tool (Windows: winget install jqlang.jq, then a new Git Bash)" >&2; exit 1; }
done
: "${AZURE_SUBSCRIPTION_ID:?set AZURE_SUBSCRIPTION_ID}"
export OPSAGENT_LOCATION=${OPSAGENT_LOCATION:-canadacentral}
az account set --subscription "$AZURE_SUBSCRIPTION_ID"
tenant=$(az account show --query tenantId -o tsv)
me=$(az ad signed-in-user show --query id -o tsv)
export OPSAGENT_OWNER=${OPSAGENT_OWNER:-$(az ad signed-in-user show --query userPrincipalName -o tsv)}
export OPSAGENT_ADMIN_PRINCIPAL_ID=$me

echo "== resource providers"
# Deploy identities are Contributor on resource groups and cannot register providers, so the
# Owner registers every namespace the templates use. A new subscription has few registered.
# Microsoft.ResourceHealth: health model Resource Health signals stay Unknown without it
# (2026-12-13).
providers=(
  Microsoft.AlertsManagement Microsoft.App Microsoft.CloudHealth Microsoft.CognitiveServices Microsoft.Consumption Microsoft.DBforPostgreSQL
  Microsoft.EventGrid Microsoft.Insights Microsoft.KeyVault Microsoft.ManagedIdentity Microsoft.Network
  Microsoft.Logic Microsoft.OperationalInsights
  Microsoft.PolicyInsights Microsoft.ResourceHealth Microsoft.ServiceBus Microsoft.Storage
)
for ns in "${providers[@]}"; do
  if [[ $(az provider show --namespace "$ns" --query registrationState -o tsv 2>/dev/null) != Registered ]]; then
    echo "registering $ns"
    az provider register --namespace "$ns" --wait --only-show-errors
  fi
done

echo "== agent app registration (sp-opsagent-local)"
app_id=$(az ad app list --display-name sp-opsagent-local --query "[0].appId" -o tsv)
mkdir -p local/secrets
chmod 700 local/secrets
if [[ -z "$app_id" ]]; then
  # --create-cert writes a PEM with the private key; no client secret is created.
  out=$(az ad sp create-for-rbac --name sp-opsagent-local --create-cert --years 1 -o json)
  app_id=$(jq -r .appId <<<"$out")
  mv "$(jq -r .fileWithCertAndPrivateKey <<<"$out")" local/secrets/sp-opsagent-local.pem
  chmod 600 local/secrets/sp-opsagent-local.pem
elif [[ ! -f local/secrets/sp-opsagent-local.pem ]]; then
  # The app exists but this machine has no certificate (new clone, or an earlier run that
  # failed before moving it): add a new one next to the old one.
  out=$(az ad app credential reset --id "$app_id" --create-cert --append --years 1 -o json)
  mv "$(jq -r .fileWithCertAndPrivateKey <<<"$out")" local/secrets/sp-opsagent-local.pem
  chmod 600 local/secrets/sp-opsagent-local.pem
fi
agent_oid=$(az ad sp show --id "$app_id" --query id -o tsv)
export OPSAGENT_AGENT_PRINCIPAL_ID=$agent_oid
# The agent-lz queue, once deploy-agent-lz has run: the event job's scale rule needs a role on it.
OPSAGENT_AGENT_SB_NAMESPACE=$(az servicebus namespace list -g rg-opsagent --query "[0].name" -o tsv 2>/dev/null || true)
export OPSAGENT_AGENT_SB_NAMESPACE

echo "== bootstrap deployment"
# GitHub's OIDC subject for this repo. With immutable subjects on (this repo) it is
# repo:owner@<ownerId>/name@<repoId>; read it from GitHub so the federated credentials match.
if command -v gh >/dev/null && gh auth status >/dev/null 2>&1; then
  repo=${REPO:-$(gh repo view --json nameWithOwner -q .nameWithOwner)}
  prefix=$(gh api "repos/$repo/actions/oidc/customization/sub" --jq '.sub_claim_prefix // empty' 2>/dev/null || true)
  if [[ -z "$prefix" ]]; then
    prefix=$(gh api "repos/$repo" --jq '"repo:\(.owner.login)@\(.owner.id)/\(.name)@\(.id)"')
  fi
  export OPSAGENT_GITHUB_SUBJECT_PREFIX=$prefix
  echo "GitHub OIDC subject: $prefix:environment:<env>"
fi
# A previous run (another window, or one interrupted with Ctrl+C) may still be deploying.
state=$(az deployment sub show --name opsagent-bootstrap --query properties.provisioningState -o tsv 2>/dev/null || true)
if [[ "$state" == "Running" || "$state" == "Accepted" ]]; then
  echo "an earlier opsagent-bootstrap deployment is still $state; waiting for it"
  az deployment sub wait --name opsagent-bootstrap --interval 15 \
    --custom "properties.provisioningState!='Running' && properties.provisioningState!='Accepted'"
fi
outputs=$(az deployment sub create --location "$OPSAGENT_LOCATION" --name opsagent-bootstrap \
  --template-file infra/bootstrap/main.bicep --parameters infra/bootstrap/main.bicepparam \
  --query properties.outputs -o json)

cid() { jq -r --arg n "$1" '.identities.value[] | select(.name == $n) | .clientId' <<<"$outputs"; }

cat <<OUT

Bootstrap done.

Agent (local): AZURE_CLIENT_ID=$app_id AZURE_TENANT_ID=$tenant
  certificate: local/secrets/sp-opsagent-local.pem (scripts/local-env.sh wires it into local/.env)

Agent (Azure, M8): id-opsagent clientId=$(jq -r .agentIdentity.value.clientId <<<"$outputs")
  (deploy-agent-lz looks it up by name; nothing to copy)

GitHub repository variables:
  AZURE_TENANT_ID=$tenant
  AZURE_SUBSCRIPTION_ID=$AZURE_SUBSCRIPTION_ID
  OPSAGENT_LOCATION=$OPSAGENT_LOCATION
  OPSAGENT_OWNER=$OPSAGENT_OWNER

GitHub environment variable AZURE_CLIENT_ID:
  vend          $(cid id-vend)
  opsagent      $(cid id-deploy-opsagent)
  sandbox       $(cid id-deploy-opsagent)
  <workload>-<env>  made by deploy-vending (workloads/<name>/landing-zone.bicepparam)

Set them all with (reads the values above from Azure):
  bash scripts/bootstrap-github.sh
OUT
