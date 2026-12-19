# azure-ops-agent

Ops Agent is a deep agent (Python, uv, LangChain/deepagents) that provisions, operates and
maintains Azure workload landing zones. Bicep with Azure Verified Modules is the only IaC,
deployed as Deployment Stacks by GitHub Actions with OIDC. The agent reads everywhere,
writes only to its sandbox resource group and to Git, and every real change goes through a PR.

POC shape (decided 2026-12-05): one Azure subscription with resource groups as landing zones,
and the agent running locally (uv + Docker Compose) against Azure targets.

Design: [architecture](docs/architecture.md) and [POC spec and plan](docs/poc-spec.md), kept in
this repo as the source of truth (see [docs/](docs/README.md)).
Status: **M0 Foundations** (weeks 1 to 2). See [docs/backlog.md](docs/backlog.md).

## Layout

The plan names four repos (ops-agent, bicep-infra, policies, agent-config). For the POC they
live as top-level folders in this one repo, so one PR can change code, policy and Bicep
together. They can be split later without changing their contents.

| Path | Holds |
| --- | --- |
| `packages/` | uv workspace: `core`, `policy`, `graph`, `tools`, `agent`, `api`, `cli` |
| `agent-config/` | Prompts, subagent definitions, skills, AGENTS.md conventions, eval sets |
| `policies/` | OPA Rego: `opsagent.authz` (tool calls) and `opsagent.change` (Bicep and what-if), tests, exceptions |
| `infra/bootstrap/` | One-time: resource groups, OIDC deploy identities, role assignments |
| `infra/governance/` | Subscription Azure Policy assignments and budgets |
| `infra/agent-lz/` | `rg-opsagent`: Key Vault, Service Bus alert queue, Foundry models, Log Analytics |
| `workloads/` | Workload Bicep the agent owns: the `pilot` reference workload (dev, test, prd) |
| `local/` | Docker Compose: Postgres, Neo4j CE, OPA, Langfuse |
| `scripts/` | Bootstrap, local env, Bicep checks, sandbox stack cleanup |
| `.github/` | CI, deploy workflows, CODEOWNERS, PR and issue templates |

## Develop

```bash
scripts/local-env.sh && docker compose -f local/docker-compose.yml --env-file local/.env up -d
uv sync                     # Python 3.12, all workspace packages + dev tools
scripts/check.sh --changed  # the CI checks for what you changed (no args: all of them)
uv run pytest --cov         # unit tests, coverage gate 70%
./scripts/test-agent.sh     # agent gate: tool/policy contract, prompt guardrails, scenarios
uv run ruff check . && uv run ruff format --check . && uv run pyright
opa test policies/rego policies/data
./scripts/check-bicep.sh    # bicep build + lint + AVM-only policy on compiled ARM
uv run opsagent-api         # API on :8000 (/healthz, /readyz, /version)
uv run opsagent --help
uv run opsagent graph migrate && uv run opsagent graph sync --full   # estate graph (needs az access)
uv run opsagent scan                       # drift + compliance scan, one issue per finding (M5)
uv run opsagent fix 42                     # fix run on finding issue #42
uv run opsagent jobs run drift-nightly     # scan + auto-fix runs
uv run opsagent jobs run alert-triage      # fired alerts -> issues, triage comment, fix run
uv run opsagent jobs serve                 # run agent-config/jobs.yaml on crons and queue events
uv run opsagent jobs run drift-check --target pilot/dev   # scan + fixes for one environment
```

Tools: [uv](https://docs.astral.sh/uv/), [Bicep CLI](https://github.com/Azure/bicep),
[OPA](https://www.openpolicyagent.org/) 1.x. On Linux, `scripts/dev/install-tools.sh` installs
the versions CI pins.

Coding agents and contributors: start with [AGENTS.md](AGENTS.md) (conventions, which checks a
change needs). Claude Code also reads `CLAUDE.md`, `.claude/` (settings, format hook, skills)
and `.mcp.json` (Microsoft Learn, Azure read-only, Bicep and Neo4j MCP servers). VS Code
settings and extension picks are in `.vscode/`; optional git hooks in `.pre-commit-config.yaml`
(`uvx pre-commit install`).

## First deploy

One script recreates everything from scratch, or finishes a partial setup (safe to re-run).
Run it from the repo root in Git Bash on Windows, as the subscription Owner, with Docker
running:

```bash
scripts/setup.sh --subscription "<subscription name or id>" --budget-emails you@example.com
```

It checks tools and sign-ins, runs the Azure bootstrap (`scripts/bootstrap-azure.sh`) and the
GitHub bootstrap (`scripts/bootstrap-github.sh`), starts the local stack, runs
`deploy-governance` and `deploy-agent-lz` in GitHub Actions (add `--with-pilot` for the
reference workload), then refreshes `local/.env`, syncs the estate graph and asks the agent a
first question. Runs on `vend`, `opsagent` and `pilot-prd` wait for your approval: the script
prints the run link and waits. `scripts/setup.sh --help` lists the options.

When something fails, or before re-running, `scripts/doctor.sh` (or `scripts/setup.sh --check`)
checks everything setup relies on and says what to fix. It changes nothing: tools, line
endings, sign-ins, resource providers, GitHub variables, each environment's OIDC subject
against its identity's federated credential, `local/.env` and the local stack.

CI runs the deploy inputs the way GitHub does, without Azure (`scripts/ci/check-deploy-paths.sh`).
It builds every `.bicepparam` with no repo variables set, checks that each `vars.X` has a default
or is set by our scripts, and that every resource provider the templates use is registered by
the bootstrap. It also runs the OPA change policy on a what-if synthesized from our own
templates. A Windows job runs the CLI and the offline preflight in Git Bash.

Deploy workflows skip themselves until the `AZURE_SUBSCRIPTION_ID` repo variable is set, so CI
stays green before the bootstrap. Details in [infra/README.md](infra/README.md).
