#!/usr/bin/env bash
# Writes local/.env for the local stack and the agent. Run from the repo root.
#  - First run: generates every local secret (Postgres, Neo4j, Langfuse, ...). Existing values
#    are never overwritten, so data volumes keep working.
#  - Every run: if `az` is signed in and the stacks exist, fills in the Azure values (agent
#    app registration, Foundry endpoint, Service Bus, Key Vault) from Azure.
# Env: LANGFUSE_ADMIN_EMAIL (default admin@opsagent.local)
set -euo pipefail
cd "$(dirname "$0")/.."

env_file=local/.env
touch "$env_file"
chmod 600 "$env_file"

has() { grep -q "^$1=" "$env_file"; }
put() { # key value: add, or replace when FORCE=1
  if ! has "$1"; then
    echo "$1=$2" >> "$env_file"
  elif [[ "${FORCE:-0}" == "1" ]]; then
    sed -i.bak "s|^$1=.*|$1=$2|" "$env_file" && rm -f "$env_file.bak"
  fi
}
rand() { openssl rand -hex "${1:-24}"; }

# ---- local secrets (generated once) ----
put POSTGRES_PASSWORD "$(rand)"
put OPSAGENT_DB_PASSWORD "$(rand)"
put NEO4J_PASSWORD "$(rand)"
put CLICKHOUSE_PASSWORD "$(rand)"
put REDIS_PASSWORD "$(rand)"
put MINIO_PASSWORD "$(rand)"
put LANGFUSE_SALT "$(rand)"
put LANGFUSE_ENCRYPTION_KEY "$(rand 32)"
put LANGFUSE_NEXTAUTH_SECRET "$(rand)"
put LANGFUSE_PUBLIC_KEY "pk-lf-$(rand 8)"
put LANGFUSE_SECRET_KEY "sk-lf-$(rand 16)"
put LANGFUSE_ADMIN_EMAIL "${LANGFUSE_ADMIN_EMAIL:-admin@opsagent.local}"
put LANGFUSE_ADMIN_PASSWORD "$(rand 12)"

# ---- agent settings for the local stack ----
# 127.0.0.1, not localhost: on Windows localhost resolves to ::1 first, and connections to
# ::1 through Docker Desktop can hang. These lines are rewritten on every run.
# shellcheck disable=SC1090
source "$env_file"
FORCE=1
put OPSAGENT_POSTGRES_URI "postgresql://opsagent:${OPSAGENT_DB_PASSWORD}@127.0.0.1:5432/opsagent"
put OPSAGENT_NEO4J_URI "bolt://127.0.0.1:7687"
put OPSAGENT_NEO4J_USER "neo4j"
put OPSAGENT_NEO4J_PASSWORD "$NEO4J_PASSWORD"
put OPSAGENT_OPA_URL "http://127.0.0.1:8181"
put OPSAGENT_TRACING_BACKEND "langfuse"
put OPSAGENT_LANGFUSE_HOST "http://127.0.0.1:3000"
put LANGFUSE_HOST "http://127.0.0.1:3000"
put OPSAGENT_REGION "canadacentral"
FORCE=0

# ---- Azure values (optional; needs az login and the bootstrap) ----
if command -v az >/dev/null && az account show >/dev/null 2>&1; then
  FORCE=1
  put AZURE_TENANT_ID "$(az account show --query tenantId -o tsv)"
  put AZURE_SUBSCRIPTION_ID "$(az account show --query id -o tsv)"
  app_id=$(az ad app list --display-name sp-opsagent-local --query "[0].appId" -o tsv 2>/dev/null || true)
  if [[ -n "$app_id" ]]; then
    put AZURE_CLIENT_ID "$app_id"
    # Windows Python can't open Git Bash paths (/c/...): write C:/... there.
    root=$(cygpath -m "$PWD" 2>/dev/null || pwd -W 2>/dev/null || pwd)
    put AZURE_CLIENT_CERTIFICATE_PATH "$root/local/secrets/sp-opsagent-local.pem"
  fi
  if outputs=$(az stack group show -g rg-opsagent -n stk-opsagent --query outputs -o json 2>/dev/null); then
    put OPSAGENT_FOUNDRY_ENDPOINT "$(jq -r .foundryOpenAiEndpoint.value <<<"$outputs")"
    put OPSAGENT_SERVICEBUS_NAMESPACE "$(jq -r .serviceBusNamespace.value <<<"$outputs")"
    put OPSAGENT_SERVICEBUS_QUEUE "$(jq -r .serviceBusQueue.value <<<"$outputs")"
    put OPSAGENT_KEYVAULT_URI "$(jq -r .keyVaultUri.value <<<"$outputs")"
    put OPSAGENT_LOG_ANALYTICS_WORKSPACE_ID "$(jq -r .logAnalyticsWorkspaceId.value <<<"$outputs")"
    # M10: with durable state on, `opsagent pause` and `runs list` on the PC use the same
    # Cosmos DB account as the jobs (needs sp-opsagent-local in cosmosDataPrincipalIds).
    cosmos=$(jq -r '.cosmosEndpoint.value // empty' <<<"$outputs")
    [[ -n "$cosmos" ]] && put OPSAGENT_COSMOS_ENDPOINT "$cosmos"
  else
    echo "note: stk-opsagent not found yet; run deploy-agent-lz, then this script again"
  fi
else
  echo "note: az is not signed in; Azure values left as they are"
fi

echo "wrote $env_file. Langfuse: http://127.0.0.1:3000 (user ${LANGFUSE_ADMIN_EMAIL})"
