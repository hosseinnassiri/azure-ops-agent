#!/usr/bin/env bash
# Run the agent's gate before changing prompts, subagents, tools, middleware or the authz
# policy: tool/policy contract, prompt guardrails and the behaviour scenarios in
# agent-config/evals/harness. Offline: no Azure, Foundry, Neo4j or Postgres needed.
# Extra arguments go to pytest, e.g. scripts/test-agent.sh -k prod -x
set -euo pipefail
cd "$(dirname "$0")/.."

if ! command -v opa >/dev/null 2>&1; then
  cat >&2 <<'MSG'
opa is not on PATH. The agent tests evaluate policies/rego with it.
  Windows: download https://openpolicyagent.org/downloads/latest/opa_windows_amd64.exe,
           rename it to opa.exe and put it in a folder on PATH (e.g. ~/bin in Git Bash).
  macOS:   brew install opa
  Linux:   https://www.openpolicyagent.org/docs/#running-opa
MSG
  exit 1
fi

export OPSAGENT_REQUIRE_OPA=1
exec uv run pytest packages/agent -q -rxX "$@"
