@AGENTS.md

## Claude Code notes

- Cloud sessions (claude.ai/code, project threads) start without `opa`, `bicep` or `shellcheck`.
  Run `scripts/dev/install-tools.sh` once, then `export PATH="$HOME/.local/bin:$PATH"`. It
  downloads from GitHub releases, which the cloud network allows (openpolicyagent.org is not).
- Cloud sessions have no Docker daemon and no Azure or Foundry credentials: the local stack,
  the sandbox image, `opsagent ask/chat/change` and `opsagent e2e` only run on the owner's
  Windows machine (Git Bash, repo at `C:\Repos\azure-ops-agent`). Say so instead of guessing
  whether they work.
- Project skills in `.claude/skills/`: `check` (which checks to run for a diff), `agent-scenario`
  (add a harness scenario for an agent change), `bump-tool-versions`.
- `.claude/settings.json` (permissions, format hook) and `.mcp.json` (Microsoft Learn, Azure
  read-only, Bicep, Neo4j) apply to local sessions only; cloud project threads use the
  claude.ai connectors instead.
- Personal overrides go in `.claude/settings.local.json` or `CLAUDE.local.md` (both git-ignored).
