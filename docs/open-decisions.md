# Open decisions

Decided 2026-11-30: region is **Canada Central** (for now), and the pilot is the
**refapi reference workload** in `workloads/pilot` (internal API on Container Apps, PostgreSQL
Flexible and Key Vault, private networking, dev and test). Swap in a real app later by
replacing that folder.

These were open when M0 was built. Each has a placeholder; search the repo for `OPEN` to
find every spot that changes when it is decided.

| Decision | Placeholder now | Where it is used |
| --- | --- | --- |
| Sandbox monthly cap | 500 | `OPSAGENT_SANDBOX_BUDGET` (budget alerts at 50/80/100%) |
| LLM monthly cap | none | Token budgets per run are set (2M change, 300k Q&A) |
| POC team and policy reviewers | `@hosseinnassiri` only | `.github/CODEOWNERS`, tags `owner` and `costCenter` |
| Success-criteria targets | as proposed in the spec | eval gates in M2 to M5 |
| VNet address spaces | agent `10.250.0.0/22`, refapi dev `10.251.0.0/23`, test `10.251.2.0/23` | `OPSAGENT_VNET_PREFIX`, `REFAPI_VNET_PREFIX`; needs the platform team's IPAM |
| Central private DNS zones | created locally | `createPrivateDnsZones` in `infra/agent-lz` |
| Foundry models per role | `azure_ai:<strong-model>` etc. | `OPSAGENT_MODEL_<ROLE>` |
