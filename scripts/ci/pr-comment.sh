#!/usr/bin/env bash
# Create or update one comment per marker on a pull request (FR-15: each stage posts its
# result on the PR). On a push to main, finds the PR the commit came from.
# Usage: pr-comment.sh <marker> <body-file>     needs GH_TOKEN, GITHUB_REPOSITORY, GITHUB_SHA
#        PR_NUMBER (optional; looked up from GITHUB_SHA when empty)
set -euo pipefail
marker="<!-- opsagent:${1:?marker} -->"
body_file=${2:?body file}
repo=${GITHUB_REPOSITORY:?}
pr=${PR_NUMBER:-}
if [[ -z "$pr" ]]; then
  pr=$(gh api "repos/$repo/commits/${GITHUB_SHA:?}/pulls" --jq '.[0].number // empty' 2>/dev/null || true)
fi
if [[ -z "$pr" ]]; then
  echo "no pull request for this commit; not commenting"
  exit 0
fi
body="$marker"$'\n'"$(cat "$body_file")"
id=$(gh api "repos/$repo/issues/$pr/comments?per_page=100" \
  --jq "[.[] | select(.body | startswith(\"$marker\"))][0].id // empty")
if [[ -n "$id" ]]; then
  gh api -X PATCH "repos/$repo/issues/comments/$id" -f body="$body" --silent
  echo "updated comment $id on #$pr"
else
  gh api -X POST "repos/$repo/issues/$pr/comments" -f body="$body" --silent
  echo "commented on #$pr"
fi
