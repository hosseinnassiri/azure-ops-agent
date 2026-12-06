#!/usr/bin/env bash
# Signs the sandbox in to Azure as sp-opsagent-local (certificate mounted read-only), then
# keeps the container alive for the run. The agent never gets the certificate's path or
# contents through its tools; the sandbox's own scripts use the az session.
set -euo pipefail
if [[ -f /run/secrets/azure.pem && -n "${AZURE_CLIENT_ID:-}" && -n "${AZURE_TENANT_ID:-}" ]]; then
  az login --service-principal --username "$AZURE_CLIENT_ID" --tenant "$AZURE_TENANT_ID" \
    --certificate /run/secrets/azure.pem --output none
  if [[ -n "${AZURE_SUBSCRIPTION_ID:-}" ]]; then
    az account set --subscription "$AZURE_SUBSCRIPTION_ID"
  fi
  echo "sandbox: signed in as $AZURE_CLIENT_ID" > /scratch/login.txt
else
  echo "sandbox: no Azure credential mounted; build, lint and policy checks only" > /scratch/login.txt
fi
exec sleep infinity
