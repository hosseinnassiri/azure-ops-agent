---
name: bump-tool-versions
description: Bump the pinned Bicep CLI, OPA, Bicep MCP server or Azure MCP server versions in azure-ops-agent, keeping every pin in sync.
---

# Bump pinned tool versions

The same tool is pinned in several places. Change all of them in one PR.

Find every pin first, since files move: `git grep -nE 'BICEP_VERSION|OPA_VERSION|BICEP_MCP|AZURE_MCP|openpolicyagent/opa:|@azure/mcp@'`

| Tool | Where it is pinned |
| --- | --- |
| Bicep CLI | `.github/workflows/ci.yml` and `deploy-vending.yml` (`BICEP_VERSION`), `local/sandbox/Dockerfile` (`BICEP_VERSION`) |
| Bicep MCP server | `local/sandbox/Dockerfile` (`BICEP_MCP_VERSION` + `BICEP_MCP_SHA512`). Keep it equal to the Bicep CLI version |
| OPA | `ci.yml`, `deploy-vending.yml`, `deploy-rg-stack.yml` (`OPA_VERSION`), `local/sandbox/Dockerfile`, `local/docker-compose.yml` (`openpolicyagent/opa:` image tag) |
| Azure MCP (agent) | `local/sandbox/Dockerfile` (`AZURE_MCP_VERSION` + `AZURE_MCP_SHA512`, NuGet `Azure.Mcp.linux-x64`) |
| Azure MCP (dev) | `.mcp.json` (`@azure/mcp@<version>`) |

Steps:
1. Check the release notes for breaking changes (Bicep linter rules, Rego v1 changes, MCP tool
   renames: `local/sandbox/bin/azure-mcp` lists tools by name).
2. NuGet hashes: the SHA512 is the catalog `packageHash` (base64) converted to hex, or compute
   it from the downloaded `.nupkg` with `sha512sum`. Download from `api.nuget.org`.
3. Update every pin, then `scripts/dev/install-tools.sh` (reads the CI pins) and
   `scripts/check.sh policies bicep agent`.
4. New Bicep linter warnings: fix them in the templates, do not silence them in
   `bicepconfig.json` without a reason.
5. The sandbox image cannot be built in a cloud session (no Docker). Ask the owner to rebuild
   it (`docker build -t opsagent-sandbox:local local/sandbox`) and run `scripts/doctor.sh`;
   the `agent-image` workflow also builds it.
