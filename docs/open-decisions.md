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
| LLM monthly cap | none beyond the subscription budget | Token budgets per run (1M change, 200k Q&A) |
| POC team and policy reviewers | `@hosseinnassiri` only | `.github/CODEOWNERS`, tag `owner` |
| Success-criteria targets | as proposed in the spec | eval gates in M2 to M5 |
| Enforce required tags | audit mode | `enforceRequiredTags` in `infra/governance` |
