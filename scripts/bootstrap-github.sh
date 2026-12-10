#!/usr/bin/env bash
# One-time GitHub setup for this repo, run by a repo admin with `gh` signed in. Creates the
# deploy environments, sets the variables printed by scripts/bootstrap-azure.sh, and adds
# labels, auto-merge and main-branch protection. Safe to re-run.
#   REPO=owner/name (default: current repo)
#   Variables: read from the opsagent-bootstrap deployment when `az` is signed in to the
#   subscription (or pass BOOTSTRAP_OUTPUTS, AZURE_TENANT_ID, AZURE_SUBSCRIPTION_ID,
#   OPSAGENT_LOCATION, OPSAGENT_OWNER yourself).
set -euo pipefail
REPO=${REPO:-$(gh repo view --json nameWithOwner -q .nameWithOwner)}
me=$(gh api user -q .id)

# environment -> deploy identity
declare -A identity=(
  [vend]=id-vend
  [opsagent]=id-deploy-opsagent
  [sandbox]=id-deploy-opsagent
)
# Workload environments (<workload>-<env>, e.g. pilot-dev) come from the vended identities
# further down.
# Environments that wait for a human: the agent's own LZ, subscription governance and vending,
# and every workload's prd (below; until the in-chat prd approval lands in M5). dev and test
# promote on their own.
reviewed=(vend opsagent)

echo "== environments"
for env in "${!identity[@]}"; do
  if [[ " ${reviewed[*]} " == *" $env "* ]]; then
    gh api -X PUT "repos/$REPO/environments/$env" --input - --silent <<JSON
{"reviewers": [{"type": "User", "id": $me}], "deployment_branch_policy": null}
JSON
  else
    gh api -X PUT "repos/$REPO/environments/$env" --silent
  fi
done

if [[ -z "${BOOTSTRAP_OUTPUTS:-}" ]] && command -v az >/dev/null \
  && dep=$(az deployment sub show --name opsagent-bootstrap -o json 2>/dev/null); then
  BOOTSTRAP_OUTPUTS=$(jq -c .properties.outputs <<<"$dep")
  AZURE_TENANT_ID=${AZURE_TENANT_ID:-$(az account show --query tenantId -o tsv)}
  AZURE_SUBSCRIPTION_ID=${AZURE_SUBSCRIPTION_ID:-$(az account show --query id -o tsv)}
  OPSAGENT_LOCATION=${OPSAGENT_LOCATION:-$(jq -r .location <<<"$dep")}
  OPSAGENT_OWNER=${OPSAGENT_OWNER:-$(az ad signed-in-user show --query userPrincipalName -o tsv)}
fi

if [[ -z "${BOOTSTRAP_OUTPUTS:-}" ]]; then
  echo "warning: no opsagent-bootstrap outputs (run scripts/bootstrap-azure.sh first, signed in" >&2
  echo "with az to the same subscription); deploy workflows skip until variables are set" >&2
else
  echo "== variables"
  for v in AZURE_TENANT_ID AZURE_SUBSCRIPTION_ID OPSAGENT_LOCATION OPSAGENT_OWNER; do
    gh variable set "$v" --repo "$REPO" --body "${!v:?$v is required with BOOTSTRAP_OUTPUTS}"
  done
  for env in "${!identity[@]}"; do
    cid=$(jq -r --arg n "${identity[$env]}" '.identities.value[] | select(.name == $n) | .clientId' <<<"$BOOTSTRAP_OUTPUTS")
    gh variable set AZURE_CLIENT_ID --repo "$REPO" --env "$env" --body "$cid"
  done
fi

# Workload environments vended later (infra/vending, M4): one GitHub environment
# <workload>-<env> per deploy identity id-deploy-<workload>-<env> in rg-opsagent-identity.
# deploy-vending does this itself when the OPSAGENT_GITHUB_ADMIN_TOKEN secret is set.
if command -v az >/dev/null && vended=$(az identity list --resource-group rg-opsagent-identity \
    --query "[?starts_with(name, 'id-deploy-') && name != 'id-deploy-opsagent'].[name, clientId]" -o tsv 2>/dev/null | tr -d '\r'); then
  echo "== vended workload environments"
  while IFS=$'\t' read -r name cid; do
    [[ -z "$name" ]] && continue
    env=${name#id-deploy-}
    if [[ "$env" == *-prd ]]; then
      gh api -X PUT "repos/$REPO/environments/$env" --input - --silent <<JSON
{"reviewers": [{"type": "User", "id": $me}], "deployment_branch_policy": null}
JSON
    else
      gh api -X PUT "repos/$REPO/environments/$env" --silent
    fi
    gh variable set AZURE_CLIENT_ID --repo "$REPO" --env "$env" --body "$cid"
    echo "$env -> $name"
  done <<<"$vended"
fi

echo "== labels"
# Labels are a convenience: retry GitHub hiccups (502s happen), then warn and go on.
label() {
  local try
  for try in 1 2 3; do
    gh api -X POST "repos/$REPO/labels" -f name="$1" -f color="$2" -f description="$3" --silent 2>/dev/null \
      && return 0
    gh api -X PATCH "repos/$REPO/labels/$1" -f color="$2" -f description="$3" --silent 2>/dev/null \
      && return 0
    sleep $((try * 3))
  done
  echo "warning: could not create or update label $1 (GitHub error); continuing" >&2
}
label poc 0e8a16 "POC work breakdown task"
label agent-finding d93f0b "Drift, compliance or triage finding from Ops Agent"
label agent-change 1d76db "Change proposed by Ops Agent"
label agent-design 5319e7 "Workload design proposed by Ops Agent (merge = sign-off)"
label allow-delete b60205 "Lets a change delete resources (policy gate)"

echo "== auto-merge (agent PRs merge once required checks pass, FR-16)"
gh api -X PATCH "repos/$REPO" -F allow_auto_merge=true -F delete_branch_on_merge=true --silent

echo "== branch protection on main"
gh api -X PUT "repos/$REPO/branches/main/protection" --input - --silent <<'JSON'
{
  "required_status_checks": {"strict": true, "contexts": ["python", "policies", "bicep"]},
  "enforce_admins": false,
  "required_pull_request_reviews": {"required_approving_review_count": 0, "require_code_owner_reviews": false},
  "restrictions": null,
  "allow_force_pushes": false,
  "allow_deletions": false
}
JSON
echo "done. Reviews are not required while there is one maintainer; raise the count when the team is named."
