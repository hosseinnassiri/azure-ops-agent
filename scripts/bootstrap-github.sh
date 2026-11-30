#!/usr/bin/env bash
# One-time GitHub setup for this repo, run by a repo admin with `gh` signed in.
# Creates the deploy environments, labels and main-branch protection. Safe to re-run.
#   REPO=owner/name (default: current repo)
set -euo pipefail
REPO=${REPO:-$(gh repo view --json nameWithOwner -q .nameWithOwner)}

echo "== environments"
for env in opsagent dev; do
  gh api -X PUT "repos/$REPO/environments/$env" --silent
done
# dev auto-deploys on merge (FR-16); "opsagent" deploys the agent's own LZ, so require a review.
me=$(gh api user -q .id)
gh api -X PUT "repos/$REPO/environments/opsagent" --input - --silent <<JSON
{"reviewers": [{"type": "User", "id": $me}], "deployment_branch_policy": null}
JSON

echo "== labels"
label() { gh api -X POST "repos/$REPO/labels" -f name="$1" -f color="$2" -f description="$3" --silent 2>/dev/null \
  || gh api -X PATCH "repos/$REPO/labels/$1" -f color="$2" -f description="$3" --silent; }
label poc 0e8a16 "POC work breakdown task"
label agent-finding d93f0b "Drift, compliance or triage finding from Ops Agent"
label agent-change 1d76db "Change proposed by Ops Agent"
label allow-delete b60205 "Lets a change delete resources (policy gate)"

echo "== branch protection on main"
gh api -X PUT "repos/$REPO/branches/main/protection" --input - --silent <<'JSON'
{
  "required_status_checks": {"strict": true, "contexts": ["python", "policies", "bicep"]},
  "enforce_admins": false,
  "required_pull_request_reviews": {"required_approving_review_count": 1, "require_code_owner_reviews": true},
  "restrictions": null,
  "allow_force_pushes": false,
  "allow_deletions": false
}
JSON
echo "done. Note: with one maintainer, required reviews block self-merge; lower the count to 0 until the team is named."
