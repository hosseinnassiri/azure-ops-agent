# Backlog

From the POC work breakdown (spec and plan, rewritten 2026-12-05 for one subscription and a
local-first agent). Each line should become a GitHub issue (template "POC task"). One thread
and one PR per milestone (or per two or three tasks), each PR green on CI before the next.

## M0 Foundations (weeks 1 to 2)

- [x] Monorepo, uv workspace with Ruff, Pyright strict, pytest and CI; first policies (PR 1)
- [x] Bootstrap for one subscription: resource groups, `id-vend` (constrained RBAC
  Administrator + Resource Policy Contributor), `id-deploy-opsagent`, `id-deploy-refapi-<env>`
  with GitHub OIDC, and `sp-opsagent-local` with a certificate (`scripts/bootstrap-azure.sh`)
- [x] Local stack: Docker Compose with Postgres, Neo4j CE, OPA and Langfuse; settings read
  `local/.env`
- [x] `infra/agent-lz` shrunk to `rg-opsagent`: Key Vault, Service Bus Basic queue, Foundry
  with model deployments, Log Analytics with a daily cap
- [x] Sandbox: `rg-sandbox` with per-run stacks, its budget, and the cleanup schedule
- [x] Subscription governance: allowed locations, required and inherited tags, budgets
- [x] refapi on resource-group stacks in `rg-refapi-dev`, `-test`, `-prod`, promoted in order
- [x] OPA: environment gates (prod needs approval), public-endpoint exceptions
- [ ] Run the bootstrap, then `deploy-governance`, `deploy-agent-lz` and `deploy-refapi` (you)
- [x] Bring the local stack up on your machine and check Langfuse, Neo4j and OPA answer
  (2026-12-05, Windows; `.gitattributes` now keeps scripts on LF)
- [ ] Tune PSRule baseline and make it blocking

## M1 Estate graph (weeks 2 to 4)
- [x] Neo4j schema migrations: uniqueness constraints, lookup indexes, vector indexes for
  Episode and Lesson (`opsagent graph migrate`)
- [x] Resource Graph sync with generic DEPENDS_ON inference (any reference to another
  resource's ID, with the property path as `via`), CONTAINS and PART_OF
- [x] Bicep code and stack sync: BicepFile, BicepModule (AVM name@version), DeploymentStack,
  DEFINED_IN and USES_MODULE (`opsagent graph sync`)
- [x] Policy compliance sync: PolicyAssignment and NON_COMPLIANT_WITH, reconciled every run
- [x] Graph tools: graph_query (read-only, 500 rows), impact_of (1 to 3 hops), similar_episodes
- [ ] Schedules: sync every 15 minutes and a nightly `--full` reconcile (with the M2 worker)
- [ ] Diagnostic settings as DEPENDS_ON (not in Resource Graph; needs the Monitor API)
- [ ] Bicep sync on merge to main (today: run `opsagent graph sync --only bicep`)

## M2 Read-only agent (weeks 4 to 6)
- [x] Orchestrator and subagents on Foundry (Entra sign-in) with Postgres checkpointer and store
- [x] Read-only tools: graph_query, impact_of, similar_episodes, resource_graph_query, log_query
- [ ] MCP wiring: Azure, Bicep, Microsoft Learn, GitHub
- [x] OPA authorization middleware on the orchestrator and every subagent, fail closed,
  JSON decision log, prod approval interrupt from `requires_approval`
- [x] `opsagent ask` / `opsagent chat` in process, with approvals at the prompt
- [ ] FastAPI threads/runs/resume and local chat UI (after the CLI proves the loop)
- [x] Langfuse tracing adapter
- [ ] Q&A golden set (40 items) and first eval run

## M3 to M5
See the POC plan: changes in dev (sandbox image, Bicep author, verifier), landing zone
vending (`infra/vending`, `lz_vendor`), then promotion, post-deploy checks with rollback,
drift and alert fix loops, and reflection.
