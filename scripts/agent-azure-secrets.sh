#!/usr/bin/env bash
# Secrets the agent needs in Azure (M8), written to the agent Key Vault in rg-opsagent. Run
# once as the admin (Key Vault Secrets Officer from the bootstrap), before deploy-agent-lz
# with agentHosting = true. Safe to run again: existing secrets are kept.
#
#   neo4j-password, neo4j-auth   generated here; the Neo4j app and the jobs read them
#   github-app-key               the GitHub App's private key (.pem), when you pass its path
#   github-webhook-secret        generated here; paste the same value into the App's webhook
#                                settings (GitHub > opsagent-bot > Webhook secret). Printed once.
#
# Usage: bash scripts/agent-azure-secrets.sh [path/to/opsagent-bot.private-key.pem]
set -euo pipefail
kv=$(az keyvault list -g rg-opsagent --query "[0].name" -o tsv)
[[ -n "$kv" ]] || { echo "no Key Vault in rg-opsagent; run deploy-agent-lz first" >&2; exit 1; }
has() { az keyvault secret show --vault-name "$kv" -n "$1" --query id -o tsv >/dev/null 2>&1; }

if has neo4j-password; then
  echo "neo4j-password: kept"
else
  pw=$(openssl rand -hex 24)
  az keyvault secret set --vault-name "$kv" -n neo4j-password --value "$pw" -o none
  az keyvault secret set --vault-name "$kv" -n neo4j-auth --value "neo4j/$pw" -o none
  echo "neo4j-password, neo4j-auth: created"
fi

if [[ $# -ge 1 ]]; then
  [[ -f "$1" ]] || { echo "no such file: $1" >&2; exit 1; }
  az keyvault secret set --vault-name "$kv" -n github-app-key --file "$1" -o none
  echo "github-app-key: stored (you can delete the downloaded .pem now)"
elif ! has github-app-key; then
  echo "github-app-key: missing; pass the App's private key file to store it"
fi

if has github-webhook-secret; then
  echo "github-webhook-secret: kept"
else
  hook=$(openssl rand -hex 32)
  az keyvault secret set --vault-name "$kv" -n github-webhook-secret --value "$hook" -o none
  echo "github-webhook-secret: created. Paste this into the GitHub App's Webhook secret:"
  echo "$hook"
fi
