# Open decisions

Decided: region **Canada Central** (for now); pilot is the **pilot** reference workload (named refapi until 2026-12-06);
one Visual Studio Professional subscription (you are Owner, 50 a month of credit) with
resource groups as landing zones; the agent runs locally first; dev and test promote on their
own, prd needs one approval.

Still open. Each has a placeholder; search the repo for `OPEN` to find every spot that
changes when it is decided.

| Decision | Placeholder now | Where it is used |
| --- | --- | --- |
| Foundry models per role | gpt-5.4 (orchestrator, strong), gpt-5.4-mini (subagents, cheap), text-embedding-3-small | `infra/agent-lz/main.bicepparam`, `OPSAGENT_MODEL_<ROLE>` |
| LLM monthly cap | 15 a month of estimated model spend (agent usage ledger), plus an Azure budget of 20 on rg-opsagent | `OPSAGENT_BUDGET_MONTHLY_MODEL_COST`, token and cost budgets per run (`OPSAGENT_BUDGET_*`), `OPSAGENT_AGENT_BUDGET` |
| POC team and policy reviewers | `@hosseinnassiri` only | `.github/CODEOWNERS`, tag `owner` |
| Success-criteria targets | as proposed in the spec | eval gates in M2 to M5 |
| Enforce required tags | audit mode | `enforceRequiredTags` in `infra/governance` |
| On-demand AKS cluster (M9, January): idle mode | stop the cluster nightly with `autoStop=true` (stopped cost about 5 to 13 a month); fallback is deleting its stack when idle if slice 1 shows the load balancer keeps billing while stopped | `docs/backlog.md` M9, dev schedule workflow, `workloads/lab/design/` |
| On-demand AKS cluster (M9): room in the 40 landing zone envelope | none yet: the envelope is at 39 of 40 and `lab` dev needs about 10. Options are lowering another workload's budgets (refdata and docjobs actual cost is far under their budgets), retiring docjobs, or raising the envelope after the January budget review | `policies/data/config.yaml` `vending.budget_envelope`, `workloads/*/landing-zone.bicepparam` |
| On-demand AKS cluster (M9): node architecture and API access | Standard_D2pls_v6 (Arm64) unless x64 images are needed; public API server limited to authorized IP ranges, which ranges still to choose | `workloads/lab/` (M9 slice 4) |
| Persistent agent (M10): durable state in Azure | Cosmos DB for NoSQL serverless (no fixed cost); alternative is Postgres Flexible Server B1ms in Azure (about 17 a month) | `docs/backlog.md` M10 slice 1, `infra/agent-lz`, `OPSAGENT_STATE_BACKEND` |
| Persistent agent (M10): people and roles | aramis as `owner` and the only `approver`; no other people yet | `policies/data/people.yaml` (M10 slice 3) |
| Persistent agent (M10): goals and targets | five goals from the ops priorities (drift age, compliance, cost, alert triage time, AVM freshness) | `agent-config/goals.yaml` (M10 slice 4) |
| Persistent agent (M10): background model spend | 3 a month for heartbeat, goal reviews, reflection and dreaming, inside the monthly cap | ledger category `background`, `OPSAGENT_BUDGET_*` (M10 slices 2 to 5) |
| Persistent agent (M10): surfaces after GitHub and the CLI | web chat in slice 6; Teams only if a Microsoft 365 tenant is available | `packages/api`, M10 slices 6 and 7 |
