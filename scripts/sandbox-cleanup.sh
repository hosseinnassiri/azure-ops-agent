#!/usr/bin/env bash
# Delete expired sandbox resource groups and their Deployment Stacks (FR-13).
# A group is expired when its name starts with rg-sbx- and its expiresAt tag (ISO 8601, UTC)
# is in the past. Groups without a parseable expiresAt are left alone and reported.
# Env: AZURE_CLIENT_ID (managed identity), SANDBOX_SUBSCRIPTION_ID. DRY_RUN=1 only reports.
set -euo pipefail

: "${SANDBOX_SUBSCRIPTION_ID:?SANDBOX_SUBSCRIPTION_ID is required}"

if [[ -n "${AZURE_CLIENT_ID:-}" ]]; then
  az login --identity --client-id "$AZURE_CLIENT_ID" --allow-no-subscriptions --output none
fi
az account set --subscription "$SANDBOX_SUBSCRIPTION_ID"

now=$(date -u +%s)
deleted=0

while IFS=$'\t' read -r name expires; do
  [[ -z "$name" ]] && continue
  if ! exp=$(date -u -d "$expires" +%s 2>/dev/null); then
    echo "skip $name: expiresAt '$expires' is not a valid timestamp"
    continue
  fi
  if (( exp > now )); then
    continue
  fi
  echo "expired: $name (expiresAt $expires)"
  if [[ "${DRY_RUN:-0}" == "1" ]]; then
    continue
  fi
  for stack in $(az stack group list --resource-group "$name" --query "[].name" -o tsv); do
    az stack group delete --resource-group "$name" --name "$stack" \
      --action-on-unmanage deleteAll --yes --output none
  done
  az group delete --name "$name" --yes --no-wait
  deleted=$((deleted + 1))
done < <(az group list \
  --query "[?starts_with(name, 'rg-sbx-') && tags.expiresAt != null].[name, tags.expiresAt]" \
  -o tsv)

echo "cleanup done: $deleted group(s) deleted"
