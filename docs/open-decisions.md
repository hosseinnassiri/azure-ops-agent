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
