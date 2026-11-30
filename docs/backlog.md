# Backlog

From the POC work breakdown. Each line should become a GitHub issue (template "POC task").
A good rhythm: one thread and one PR per milestone (or per two or three tasks), each PR green
on CI before the next starts.

## M0 Foundations (weeks 1 to 2) - this PR

- [x] Repo conventions: CODEOWNERS, PR and issue templates, labels and branch protection script
  (`scripts/bootstrap-github.sh`, to run once). The four planned repos are folders here.
- [x] uv workspace with Ruff, Pyright strict, pytest (70% coverage gate) and CI
- [x] Bicep (AVM) for the agent LZ: ACA environment, Postgres Flexible, Neo4j CE on ACA,
  Langfuse, Key Vault, Service Bus, dynamic sessions pool, private DNS
- [x] Sandbox subscription guardrails: budget, `id-opsagent-sbx` rights, TTL cleanup job
- [x] OIDC identities (`id-deploy-dev`, `id-deploy-opsagent`) and the GitHub `dev` environment
  (Bicep + scripts; to run once)
- [x] Pilot workload: reference workload `refapi` in `workloads/pilot` as a stack per
  environment (dev, test); region Canada Central
- [ ] Deploy refapi to dev and test, and give `id-opsagent` Reader on both subscriptions
- [x] Policies: AVM only, required tags, no public endpoints, allowed regions, plus tests;
  tool authorization (`opsagent.authz`) as a head start on M2
- [ ] Run the bootstrap and the first `deploy-agent-lz` (needs subscriptions and region)
- [ ] Tune PSRule baseline and make it blocking
- [ ] Langfuse blob storage for events and media; Neo4j nightly dump
- [ ] Request Microsoft Foundry quota (risk: model availability in region)

## M1 Estate graph (weeks 2 to 4)
- [ ] Neo4j schema migration script (constraints and vector indexes from the spec)
- [ ] Resource Graph sync with DEPENDS_ON inference
- [ ] Bicep code sync on merge to main
- [ ] Policy compliance sync
- [ ] Graph tools: graph_query, impact_of, similar_episodes

## M2 Read-only agent (weeks 4 to 6)
- [ ] Orchestrator and estate_analyst with Postgres checkpointer and store
- [ ] MCP wiring: Azure, Bicep, Microsoft Learn, GitHub
- [ ] OPA authorization middleware and decision log (client in `packages/policy`)
- [ ] FastAPI threads/runs/resume, Agent Chat UI with Entra ID, CLI commands
- [ ] Langfuse tracing adapter and OTel to App Insights
- [ ] Q&A golden set (40 items) and first eval run

## M3 to M5
See the POC plan: drift and compliance jobs, alert triage, reflection; sandbox image, Bicep
author and verifier, approvals, dev auto-merge, /fix; eval and audit review.
