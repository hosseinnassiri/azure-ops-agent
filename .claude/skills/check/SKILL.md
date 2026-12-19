---
name: check
description: Run the right local checks for the current change in azure-ops-agent before committing or opening a PR (ruff, pyright, pytest, agent gate, OPA, Bicep, shellcheck).
---

# Check a change before pushing

1. Make sure the tools exist. In a cloud session (Linux, no `opa`/`bicep`/`shellcheck`):
   `scripts/dev/install-tools.sh && export PATH="$HOME/.local/bin:$PATH"`.
2. Run the checks for what changed:
   `scripts/check.sh --changed`
   It maps changed paths (against `origin/main`, including untracked files) to the CI jobs
   `python`, `agent`, `policies`, `bicep`, `shell` and prints a summary line per check.
   Name checks explicitly to run only those (`scripts/check.sh python agent`), or no arguments
   for everything. `--fix` runs `ruff --fix`, `ruff format` and `opa fmt -w` first.
3. While fixing a failure, re-run only the failing piece, for example
   `uv run pytest packages/tools -q -k drift`, `scripts/test-agent.sh -k prd -x`,
   `opa test policies/rego policies/data -r vending`. Run the full `--changed` set once more
   at the end.
4. Report honestly: name each check that ran and its result. If a check could not run (no
   Docker, no Azure, missing tool), say so; do not call it passed.

Extra rules from AGENTS.md ("Which checks a change needs"):
- Agent behaviour changes (prompts, subagents, tools, middleware, authz policy) also need a
  scenario: use the `agent-scenario` skill.
- New Bicep parameters or `vars.X` in workflows: `scripts/ci/check-deploy-paths.sh` (part of
  the `bicep` check).
- Things CI cannot check from the cloud (deploy workflows, the Docker sandbox, `opsagent e2e`)
  must be run on the owner's Windows machine; list them in the PR's "How it was checked".
