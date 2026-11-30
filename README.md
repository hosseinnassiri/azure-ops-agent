# azure-ops-agent

Ops Agent is a deep agent (Python, uv, LangChain/deepagents) that provisions, operates and
maintains Azure workload landing zones. Bicep with Azure Verified Modules is the only IaC,
deployed as Deployment Stacks by GitHub Actions with OIDC. The agent reads everywhere,
writes only to a sandbox subscription and to Git, and every real change goes through a PR.

Design: [architecture](https://claude.ai/artifact/9Xo3oCqHyrJgX53HNcDtNL) and
[POC spec and plan](https://claude.ai/artifact/E13L6XTX74ftCGzLbME5ji).
Status: **M0 Foundations** (weeks 1 to 2). See [docs/backlog.md](docs/backlog.md).

## Layout

The plan names four repos (ops-agent, bicep-infra, policies, agent-config). For the POC they
live as top-level folders in this one repo, so one PR can change code, policy and Bicep
together. They can be split later without changing their contents.

| Path | Holds |
| --- | --- |
| `packages/` | uv workspace: `core`, `policy`, `tools`, `agent`, `api`, `cli` |
| `agent-config/` | Prompts, subagent definitions, skills, AGENTS.md conventions, eval sets |
| `policies/` | OPA Rego: `opsagent.authz` (tool calls) and `opsagent.change` (Bicep and what-if), tests, exceptions |
| `infra/agent-lz/` | Bicep (AVM) for the agent's own landing zone |
| `infra/sandbox/` | Sandbox subscription guardrails: budget, sandbox identity rights |
| `infra/bootstrap/` | One-time OIDC deploy identities and role assignments |
| `workloads/` | Workload Bicep the agent owns: the `refapi` pilot reference workload |
| `scripts/` | Bootstrap, Bicep checks, sandbox TTL cleanup |
| `.github/` | CI, deploy workflows, CODEOWNERS, PR and issue templates |

## Develop

```bash
uv sync                     # Python 3.12, all workspace packages + dev tools
uv run pytest --cov         # unit tests, coverage gate 70%
uv run ruff check . && uv run ruff format --check . && uv run pyright
opa test policies/rego policies/data
./scripts/check-bicep.sh    # bicep build + lint + AVM-only policy on compiled ARM
uv run opsagent-api         # API on :8000 (/healthz, /readyz, /version)
uv run opsagent --help
```

Tools: [uv](https://docs.astral.sh/uv/), [Bicep CLI](https://github.com/Azure/bicep),
[OPA](https://www.openpolicyagent.org/) 1.x.

## First deploy

1. Pick the subscriptions (agent LZ, sandbox, refapi dev and test) and review the remaining
   items in [docs/open-decisions.md](docs/open-decisions.md). Region: Canada Central.
2. `scripts/bootstrap-azure.sh` (Azure admin): OIDC identities and role assignments.
3. `scripts/bootstrap-github.sh` (repo admin): environments, labels, branch protection.
4. Set the printed variables and the secrets listed in
   [infra/README.md](infra/README.md) on the `opsagent` and `dev` environments.
5. Run the `deploy-agent-lz` workflow, then `deploy-pilot`.

Deploy workflows skip themselves until `AZURE_CLIENT_ID` is set, so CI stays green before
the bootstrap.
