#!/usr/bin/env bash
# M9 slice 1: measure what a stopped AKS cluster still bills (docs/backlog.md, M9).
#
# Owner-run on the PC (az logged in, Owner on the subscription); the agent never runs this.
# It creates one throwaway Free tier cluster with one Standard_D2pls_v6 node in its own
# resource group, stops it, and later reports what remains in the node resource group and
# what Cost Management billed for each resource while the cluster was stopped.
#
#   scripts/dev/aks-stopped-cost-test.sh create    # ~10 min, about 0.15 CAD while it runs
#   scripts/dev/aks-stopped-cost-test.sh report    # any time; the useful numbers come 24-48 h
#                                                  # after the stop (Cost Management lags)
#   scripts/dev/aks-stopped-cost-test.sh delete    # removes everything; do this when done
#
# Decision rule (M9 slice 2 waits on it): if the load balancer (outbound rule) or the OS disk
# bills while stopped, idle mode becomes "delete the stack" instead of "stop the cluster".
# The state file records the times; it stays in .opsagent/ (git-ignored).
set -euo pipefail

rg=${AKS_TEST_RESOURCE_GROUP:-rg-aks-costtest}
cluster=${AKS_TEST_CLUSTER:-aks-costtest}
node_rg="${rg}-nodes"
location=canadacentral
vm_size=${AKS_TEST_VM_SIZE:-Standard_D2pls_v6}
state_file=".opsagent/aks-cost-test.json"
az_cmd=${AZ:-az}

die() { echo "error: $*" >&2; exit 1; }
now() { date -u +%Y-%m-%dT%H:%M:%SZ; }

save_state() { # key value
  mkdir -p "$(dirname "$state_file")"
  [[ -f $state_file ]] || echo '{}' >"$state_file"
  local tmp
  tmp=$(mktemp)
  jq --arg k "$1" --arg v "$2" '.[$k] = $v' "$state_file" >"$tmp" && mv "$tmp" "$state_file"
}
get_state() { [[ -f $state_file ]] && jq -r --arg k "$1" '.[$k] // empty' "$state_file" || true; }

cmd_create() {
  command -v jq >/dev/null || die "jq is required"
  "$az_cmd" account show --query id -o tsv >/dev/null || die "az login first"
  if "$az_cmd" group exists -n "$rg" | grep -qi true; then
    die "$rg already exists; run '$0 delete' first"
  fi
  echo "creating $rg and $cluster ($vm_size, Free tier, 1 node, 30 GB OS disk)"
  "$az_cmd" group create -n "$rg" -l "$location" \
    --tags workload=aks-costtest environment=dev owner=aramis costCenter=poc managedBy=manual \
    -o none
  save_state createdAt "$(now)"
  "$az_cmd" aks create -g "$rg" -n "$cluster" -l "$location" --tier free \
    --node-count 1 --node-vm-size "$vm_size" --node-osdisk-size 30 --nodepool-name system \
    --node-resource-group "$node_rg" --network-plugin azure --network-plugin-mode overlay \
    --no-ssh-key --enable-managed-identity -o none
  save_state runningSince "$(now)"
  echo "running; resources in $node_rg while running:"
  "$az_cmd" resource list -g "$node_rg" --query "[].{type:type,name:name}" -o table
  echo "stopping $cluster"
  "$az_cmd" aks stop -g "$rg" -n "$cluster"
  save_state stoppedAt "$(now)"
  echo "stopped at $(get_state stoppedAt). Run '$0 report' now, and again after 24 and 48 hours."
}

cmd_report() {
  command -v jq >/dev/null || die "jq is required"
  local sub stopped
  sub=$("$az_cmd" account show --query id -o tsv)
  stopped=$(get_state stoppedAt)
  echo "== cluster =="
  "$az_cmd" aks show -g "$rg" -n "$cluster" \
    --query "{power:powerState.code,tier:sku.tier,node_rg:nodeResourceGroup}" -o table
  echo "created $(get_state createdAt), running since $(get_state runningSince), stopped at ${stopped:-?}"
  if [[ -n $stopped ]]; then
    echo "hours stopped so far: $(( ( $(date -u +%s) - $(date -u -d "$stopped" +%s) ) / 3600 ))"
  fi
  echo
  echo "== what is left in the node resource group while stopped =="
  "$az_cmd" resource list -g "$node_rg" \
    --query "[].{type:type,name:name,sku:sku.name}" -o table
  echo
  echo "== load balancer outbound rules (billed per rule-hour while they exist) =="
  "$az_cmd" network lb list -g "$node_rg" \
    --query "[].{lb:name,sku:sku.name,outboundRules:length(outboundRules),rules:length(loadBalancingRules)}" \
    -o table
  echo
  echo "== cost by resource, from the stop date (CAD, actual, pre-tax) =="
  # Full URL: a leading slash would be rewritten by Git Bash path conversion.
  local url body from
  url="https://management.azure.com/subscriptions/${sub}/providers/Microsoft.CostManagement/query?api-version=2023-11-01"
  from=$(date -u -d "${stopped:-$(get_state createdAt)}" +%Y-%m-%dT00:00:00Z)
  for g in "$rg" "$node_rg"; do
    body=$(jq -n --arg from "$from" --arg to "$(date -u +%Y-%m-%dT23:59:59Z)" --arg g "$g" '{
      type: "ActualCost", timeframe: "Custom",
      timePeriod: {from: $from, to: $to},
      dataset: {granularity: "Daily",
        aggregation: {totalCost: {name: "Cost", function: "Sum"}},
        grouping: [{type: "Dimension", name: "ResourceId"}],
        filter: {dimensions: {name: "ResourceGroupName", operator: "In", values: [$g]}}}}')
    echo "-- $g"
    # The cost API answers 429 to bursts: retry a few times with a pause.
    out=""
    for attempt in 1 2 3 4 5; do
      if out=$("$az_cmd" rest --method post --url "$url" --body "$body" -o json 2>/dev/null); then
        break
      fi
      out=""
      echo "   cost API busy, retry $attempt in 30 s"
      sleep 30
    done
    if [[ -z $out ]]; then echo "   no answer; try again later"; continue; fi
    jq -r '.properties as $p
      | ($p.columns | map(.name)) as $cols
      | $p.rows[] | [ .[($cols | index("UsageDate"))], (.[($cols | index("Cost"))] | tostring),
                      (.[($cols | index("ResourceId"))] | split("/") | last) ] | @tsv' <<<"$out" \
      | sort | awk -F'\t' '{printf "   %s  %8.4f  %s\n", $1, $2, $3}'
  done
  echo
  echo "Read it as: a resource with cost on days after the stop keeps billing while stopped."
  echo "Cost data lags up to 24-48 h; record the result in docs/backlog.md M9 slice 1."
}

cmd_delete() {
  echo "deleting $rg (and the node resource group with it)"
  "$az_cmd" group delete -n "$rg" --yes --no-wait
  echo "deletion started; confirm with: az group exists -n $rg"
}

case ${1:-} in
  create) cmd_create ;;
  report) cmd_report ;;
  delete) cmd_delete ;;
  *) die "usage: $0 create|report|delete" ;;
esac
