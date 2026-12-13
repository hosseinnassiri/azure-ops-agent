#!/usr/bin/env bash
# Agent container start (M8): get the repo, start OPA on its policies, then run
# `opsagent <args>` from the repo root (e.g. `jobs run drift-nightly`).
#
# OPSAGENT_REPO      owner/name to clone (public, so no token is needed to read it)
# OPSAGENT_REPO_DIR  use this checkout instead of cloning (a bind mount when testing on a PC)
set -euo pipefail
repo="${OPSAGENT_REPO:-hosseinnassiri/azure-ops-agent}"
dir="${OPSAGENT_REPO_DIR:-/repo}"
mkdir -p /scratch
if [[ ! -e "$dir/.git" ]]; then
  git clone --quiet --filter=blob:none "https://github.com/${repo}.git" "$dir"
fi
git config --global --add safe.directory "$dir"
git config --global user.name "${OPSAGENT_GIT_NAME:-opsagent}"
git config --global user.email "${OPSAGENT_GIT_EMAIL:-opsagent@users.noreply.github.com}"

# The agent's authorization policy (OpaAuthzMiddleware) on main's policies. A run's own
# checks use the read-only copy from its worktree, as on a PC.
opa run --server --addr=127.0.0.1:8181 "$dir/policies/rego" "$dir/policies/data" \
  >/scratch/opa.log 2>&1 &
for _ in $(seq 1 30); do
  curl -fsS http://127.0.0.1:8181/health >/dev/null 2>&1 && break
  sleep 1
done
export OPSAGENT_OPA_URL="${OPSAGENT_OPA_URL:-http://127.0.0.1:8181}"

cd "$dir"
exec opsagent "$@"
