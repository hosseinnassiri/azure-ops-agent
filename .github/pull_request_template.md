## What and why

## How it was checked
- [ ] `uv run pytest` / `ruff` / `pyright`
- [ ] `./scripts/test-agent.sh` (prompts, subagents, tools, middleware or authz policy changed)
- [ ] `opa test policies/rego policies/data`
- [ ] `./scripts/check-bicep.sh`

## Risk
<!-- What could break, and how to roll back. -->
