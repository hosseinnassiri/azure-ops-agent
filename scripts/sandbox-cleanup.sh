#!/usr/bin/env bash
# Sweep rg-sandbox so verification runs never keep costing money (FR-13).
#
# Each run deploys its own Deployment Stack, stk-sbx-<runId>, tagged expiresAt (ISO 8601,
# UTC), and normally deletes it itself when the run ends. This job is the safety net:
#   1. A stack whose expiresAt is in the past is deleted with deleteAll.
#   2. A stack with no (or an unparseable) expiresAt is deleted once it is older than
#      MAX_AGE_HOURS, judged by its creation time.
#   3. A resource that no stack manages (left behind by an older run or a failed delete) is
#      deleted once it is older than MAX_AGE_HOURS. rg-sandbox holds nothing long-lived.
# Needs an az login with Contributor on the group. DRY_RUN=1 only reports.
set -euo pipefail

rg=${SANDBOX_RESOURCE_GROUP:-rg-sandbox}
max_age_h=${MAX_AGE_HOURS:-4}
now=$(date -u +%s)
cutoff=$(( now - max_age_h * 3600 ))
dry=${DRY_RUN:-0}
deleted=0

# --- 1 and 2: stacks -----------------------------------------------------------------------

stacks=$(az stack group list --resource-group "$rg" --output json)
echo "stacks in $rg:"
jq -r '.[] | "  \(.name) expiresAt=\(.tags.expiresAt // "none") state=\(.provisioningState) resources=\(.resources | length)"' <<<"$stacks"

while IFS=$'\t' read -r name expires created; do
  [[ -z "$name" ]] && continue
  if exp=$(date -u -d "$expires" +%s 2>/dev/null); then
    (( exp > now )) && continue
    why="expired at $expires"
  else
    born=$(date -u -d "$created" +%s 2>/dev/null || echo 0)
    (( born > cutoff )) && continue
    why="no expiresAt tag, created $created (over ${max_age_h} h ago)"
  fi
  echo "delete stack $name: $why"
  [[ "$dry" == "1" ]] && continue
  if ! az stack group delete --resource-group "$rg" --name "$name" \
      --action-on-unmanage deleteAll --yes --output none; then
    echo "  failed to delete $name; the next run retries. Resources it could not delete:"
    az stack group show --resource-group "$rg" --name "$name" --output json |
      jq -r '.failedResources[]? | "    \(.id | split("/") | .[-2:] | join("/")): \(.error.code // "") \(.error.message // "" | .[0:300])"' || true
  fi
  deleted=$((deleted + 1))
done < <(jq -r '.[] | select(.name | startswith("stk-sbx-"))
  | [.name, (.tags.expiresAt // "missing"), (.systemData.createdAt // "")] | @tsv' <<<"$stacks")

# --- 3: resources no stack manages ---------------------------------------------------------

# Re-read: the deletes above removed stacks and their resources.
managed=$(az stack group list --resource-group "$rg" --output json |
  jq '[.[].resources[]?.id | ascii_downcase]')
resources=$(az rest --method get \
  --url "/subscriptions/{subscriptionId}/resourceGroups/$rg/resources?\$expand=createdTime&api-version=2021-04-01" \
  --output json | jq '.value')

echo "resources in $rg: $(jq length <<<"$resources"), managed by a stack: $(jq length <<<"$managed")"

# Container apps before their environment, and both before the Log Analytics workspace.
orphans=$(jq -r --argjson managed "$managed" --argjson cutoff "$cutoff" '
  def rank: (.type | ascii_downcase) as $t
    | if $t == "microsoft.app/containerapps" then 0
      elif $t == "microsoft.app/managedenvironments" then 1
      elif $t == "microsoft.operationalinsights/workspaces" then 3
      else 2 end;
  [.[] | select((.id | ascii_downcase) as $id | ($managed | any(.[]; . == $id)) | not)
       | select((.createdTime // "1970-01-01T00:00:00Z" | sub("\\.[0-9]+"; "") | sub("\\+00:00$"; "Z") | fromdateiso8601) < $cutoff)]
  | sort_by(rank) | .[] | [.id, .type, (.createdTime // "unknown")] | @tsv' <<<"$resources")

while IFS=$'\t' read -r id type created; do
  [[ -z "$id" ]] && continue
  echo "delete orphan ${id##*/} ($type, created $created, in no stack)"
  [[ "$dry" == "1" ]] && continue
  az resource delete --ids "$id" --output none ||
    echo "  failed to delete ${id##*/}; the next run retries"
  deleted=$((deleted + 1))
done <<<"$orphans"

echo "cleanup done: $deleted deletion(s) in $rg$([[ "$dry" == "1" ]] && echo ' (dry run: nothing deleted)')"
