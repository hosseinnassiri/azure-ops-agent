# Skills

Each skill is a folder with a `SKILL.md` (name and description in front matter, then the
instructions) and any templates or scripts it needs. Only names and descriptions sit in the
base prompt; the rest loads when the agent picks the skill (FR-5).

Skills load in change, design and build runs (`opsagent change`, `opsagent design`,
`opsagent build`), from `/workspace/agent-config/skills/` in the
run's sandbox, so a run uses the skills on origin/main.

| Skill | Use |
| --- | --- |
| `design-workload` | Design a workload from a plain-language request: `workloads/<name>/design/` (M6) |
| `build-from-design` | Build a workload from its merged design: landing zone, then main.bicep (M6) |
| `add-container-app` | Add a second Container App to a workload's environment |
| `add-redis` | Add Azure Managed Redis to a workload (dev first) |
| `drift-remediation` | Turn a drift finding into a Bicep change, or decide the code should change |
| `policy-remediation` | Fix a policy finding (tags, region, public access) in Bicep |
| `vend-workload-lz` | Vend a workload landing zone: `workloads/<name>/landing-zone.bicepparam` (M4) |
