# Open decisions

These were open when M0 was built. Each has a placeholder; search the repo for `OPEN` to
find every spot that changes when it is decided.

| Decision | Placeholder now | Where it is used |
| --- | --- | --- |
| Pilot workload | `workloads/pilot` deploys a resource group, identity and private Key Vault | `workloads/pilot/*`, `OPSAGENT_PILOT_WORKLOAD` |
| Azure region | `swedencentral` | `OPSAGENT_LOCATION`, `policies/data/config.yaml` allowed_locations |
| Sandbox monthly cap | 500 | `OPSAGENT_SANDBOX_BUDGET` (budget alerts at 50/80/100%) |
| LLM monthly cap | none | Token budgets per run are set (2M change, 300k Q&A) |
| POC team and policy reviewers | `@hosseinnassiri` only | `.github/CODEOWNERS`, tags `owner` and `costCenter` |
| Success-criteria targets | as proposed in the spec | eval gates in M2 to M5 |
| Agent VNet address space | `10.250.0.0/22` | `OPSAGENT_VNET_PREFIX`; needs the platform team's IPAM |
| Central private DNS zones | created locally | `createPrivateDnsZones` in `infra/agent-lz` |
| Foundry models per role | `azure_ai:<strong-model>` etc. | `OPSAGENT_MODEL_<ROLE>` |
