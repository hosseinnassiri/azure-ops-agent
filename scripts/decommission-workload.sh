#!/usr/bin/env bash
# Remove a vended workload from Azure: its workload stacks and its landing zone.
#
#   scripts/decommission-workload.sh <workload>        (DRY_RUN=1 only reports)
#
# Every stack this repo deploys uses actionOnUnmanage detachAll, and deploy-vending ignores a
# deleted landing-zone.bicepparam, so deleting a workload's folder leaves everything running.
# This script is the removal path, run by the decommission-workload workflow as id-vend
# (Contributor + constrained RBAC Administrator on the subscription), after one approval on
# the GitHub "vend" environment.
#
#   1. stk-<workload>-<env> in rg-<workload>-<env>, for dev, test and prd, with deleteAll:
#      the workload's apps, data, alerts and health models. A failure here is a warning:
#      step 2 deletes the resource groups anyway.
#   2. stk-lz-<workload> (subscription) with deleteAll: the resource groups, app, health and
#      deploy identities (with their GitHub federated credentials), role assignments, the
#      cost-guard policy assignments and the budgets.
#   3. Check that no rg-<workload>-*, identity or budget-<workload>-* is left; exit 1 if any.
#
# Key Vaults with purge protection stay soft-deleted for their retention (7 days for the
# workloads here), so the same vault name can't be reused before then.
set -euo pipefail

wl=${1:?usage: decommission-workload.sh <workload>}
dry=${DRY_RUN:-0}
identity_rg=${OPSAGENT_IDENTITY_RESOURCE_GROUP:-rg-opsagent-identity}
envs=(dev test prd)
summary=${GITHUB_STEP_SUMMARY:-/dev/null}

if [[ ! "$wl" =~ ^[a-z][a-z0-9-]{1,22}$ ]]; then
  echo "::error::bad workload name '$wl'"
  exit 1
fi
case "$wl" in
  opsagent|sandbox|vend|platform|deploy) echo "::error::'$wl' is a platform name, not a workload"; exit 1 ;;
esac

sub=$(az account show --query id -o tsv)
say() { echo "$*"; echo "$*" >> "$summary"; }

say "### Decommission $wl$([[ "$dry" == "1" ]] && echo " (dry run)")"
say ""

# --- 1: workload stacks ----------------------------------------------------------------------
for env in "${envs[@]}"; do
  rg="rg-$wl-$env"
  stack="stk-$wl-$env"
  if [[ $(az group exists --name "$rg") != "true" ]]; then
    say "- $rg: not found, skipped"
    continue
  fi
  if ! az stack group show --resource-group "$rg" --name "$stack" --output json > stack.json 2>/dev/null; then
    say "- $stack: not found in $rg"
    continue
  fi
  say "- $stack: $(jq '.resources | length' stack.json) managed resources, deleting with deleteAll"
  jq -r '.resources[].id | split("/") | "    \(.[-2])/\(.[-1])"' stack.json
  if [[ "$dry" == "1" ]]; then continue; fi
  if ! az stack group delete --resource-group "$rg" --name "$stack" \
      --action-on-unmanage deleteAll --yes --output none; then
    say "  - ::warning:: $stack did not delete cleanly; the resource group delete below removes what is left"
  fi
done

# --- 2: landing zone -------------------------------------------------------------------------
lz="stk-lz-$wl"
if az stack sub show --name "$lz" --output json > lz.json 2>/dev/null; then
  say "- $lz: $(jq '.resources | length' lz.json) managed resources, deleting with deleteAll"
  jq -r '.resources[].id | split("/") | "    \(.[-2])/\(.[-1])"' lz.json
  if [[ "$dry" != "1" ]]; then
    az stack sub delete --name "$lz" --action-on-unmanage deleteAll --yes --output none
  fi
else
  say "- $lz: not found"
fi

if [[ "$dry" == "1" ]]; then exit 0; fi

# --- 3: check nothing is left ----------------------------------------------------------------
left=()
budgets=$(az rest --method get \
  --url "/subscriptions/$sub/providers/Microsoft.Consumption/budgets?api-version=2023-05-01" \
  --query "value[].name" -o tsv 2>/dev/null || true)
for env in "${envs[@]}"; do
  if [[ $(az group exists --name "rg-$wl-$env") == "true" ]]; then
    left+=("resource group rg-$wl-$env")
  fi
  if az identity show --resource-group "$identity_rg" --name "id-deploy-$wl-$env" \
      --output none 2>/dev/null; then
    left+=("identity id-deploy-$wl-$env in $identity_rg")
  fi
  if grep -qxF "budget-$wl-$env" <<<"$budgets"; then
    left+=("budget budget-$wl-$env")
  fi
done
say ""
if (( ${#left[@]} )); then
  say "**Left behind** (delete by hand or re-run):"
  for item in "${left[@]}"; do say "- $item"; done
  exit 1
fi
say "**$wl removed**: no resource groups, deploy identities or budgets left."
