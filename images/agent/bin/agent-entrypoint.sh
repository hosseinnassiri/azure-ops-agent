#!/usr/bin/env bash
# Agent container start (M8): get the repo, start OPA on its policies, then run
# `opsagent <args>` from the repo root (e.g. `jobs run drift-nightly`).
#
# OPSAGENT_REPO           owner/name to clone (public, so no token is needed to read it)
# OPSAGENT_REPO_DIR       use this checkout instead of cloning (a bind mount when testing)
# OPSAGENT_STATE_DIR      a mounted share (Azure Files) for what outlives the container: the
#                         model-spend ledger (.opsagent/usage), job logs (.opsagent/logs),
#                         run transcripts (.opsagent/transcripts) and, until Cosmos DB is on,
#                         the run records and pause flag (.opsagent/state)
# OPSAGENT_GITHUB_APP_ID  act on GitHub as the App: Git pushes and gh calls get installation
#                         tokens from opsagent-github-token (key in the agent Key Vault)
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
if [[ -n "${OPSAGENT_GITHUB_APP_ID:-}" ]]; then
  git config --global credential.https://github.com.helper "!opsagent-github-token --git"
fi
if [[ -n "${OPSAGENT_STATE_DIR:-}" ]]; then
  mkdir -p "$dir/.opsagent"
  for d in usage logs transcripts state; do
    mkdir -p "$OPSAGENT_STATE_DIR/$d"
    [[ -L "$dir/.opsagent/$d" ]] || ln -s "$OPSAGENT_STATE_DIR/$d" "$dir/.opsagent/$d"
  done
fi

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
