#!/usr/bin/env bash
# Delete expired verification stacks in rg-sandbox (FR-13). Each verification run deploys
# its own Deployment Stack, stk-sbx-<runId>, tagged expiresAt (ISO 8601, UTC). A stack whose
# expiresAt is in the past is deleted with deleteAll, which removes every resource it
# created. Stacks without a parseable expiresAt are reported and left alone.
# Needs an az login with Contributor on the group. DRY_RUN=1 only reports.
set -euo pipefail

rg=${SANDBOX_RESOURCE_GROUP:-rg-sandbox}
now=$(date -u +%s)
deleted=0

while IFS=$'\t' read -r name expires; do
  [[ -z "$name" ]] && continue
  if ! exp=$(date -u -d "$expires" +%s 2>/dev/null); then
    echo "skip $name: expiresAt '$expires' is not a valid timestamp"
    continue
  fi
  (( exp > now )) && continue
  echo "expired: $name (expiresAt $expires)"
  [[ "${DRY_RUN:-0}" == "1" ]] && continue
  az stack group delete --resource-group "$rg" --name "$name" \
    --action-on-unmanage deleteAll --yes --output none
  deleted=$((deleted + 1))
done < <(az stack group list --resource-group "$rg" \
  --query "[?starts_with(name, 'stk-sbx-')].[name, tags.expiresAt || 'missing']" -o tsv)

echo "cleanup done: $deleted stack(s) deleted in $rg"
