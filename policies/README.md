# Policies (OPA / Rego)

Principles as code. Each rule set says what it enforces and why; CODEOWNERS review every change.

| Package | Input | Enforced at | Rules |
| --- | --- | --- | --- |
| `opsagent.authz` | tool call (run, tool, target, context) | agent middleware, before every tool call | allow-list of tools; `sandbox_deploy` only to sandbox; `promote` and `redeploy_stack` follow the environment gate in `data/config.yaml` (dev and test automatic, prd needs one approval); deletes always need approval; token budget |
| `opsagent.change` | compiled ARM JSON (`bicep build`) | CI and the verifier | AVM modules only, unless excepted |
| `opsagent.vending` | landing zone request (`workloads/<name>/landing-zone.bicepparam` values) with every landing zone as data | CI, the agent's sandbox, `deploy-vending` | name, environments, budgets per environment and across all landing zones, VNet ranges from the pool without overlaps, app roles, cost guard baseline |
| `opsagent.design` | workload design (`workloads/<name>/design/design.yaml`) with every landing zone as data | `design_check` in the agent's sandbox, CI | name, region, Learn reference architecture, all five WAF pillars, budgets inside the vending limits, estimate inside each budget, AVM modules, no cost-guard types, Entra or managed identity auth, diagnostics and alerts per component, public data endpoints only by exception |
| `opsagent.conformance` | a built workload against its design: the landing zone request and a `bicep snapshot` of each `<env>.bicepparam` | `opsagent-design-check` (the `design` step of `bicep_validate`), CI | landing zone environments, budgets and app roles as designed; a parameter file per design environment; per environment exactly the designed component types (supporting types such as diagnostic settings, alerts and role assignments excluded), the designed SKUs, `autoStop` tag on `auto_stop` components in dev |
| `opsagent.feedback` | one environment's nightly scan: what-if changes (flattened) and Azure Policy states | `opsagent scan`, in the scan's sandbox | drift classes (modified, missing, unknown), noise property paths, non-compliant policy states, which findings the agent fixes on its own (`feedback_loop` in `data/config.yaml`: dev and test only) |
| `opsagent.change` | what-if JSON (`--no-pretty-print`) | deploy workflow and the verifier | required tags, allowed regions, no public network access on data services unless excepted, deletes need the `allow-delete` label |

Data:
- `data/config.yaml`: allowed regions (Canada Central), required tags, private-only types,
  environment gates, vending limits.
- `data/exceptions.yaml`: raw resources and public endpoints allowed by exception, each with a
  reason and approver. The POC's public endpoints are recorded here (no private endpoints on
  the 50 a month credit); resource groups may be globs (`rg-*-dev`) so vended landing zones
  are covered.

Azure Policy at subscription scope (`infra/governance`) backs up the region and tag rules.

```bash
opa test policies/rego policies/data -v
opa eval -d policies/rego -d policies/data -i whatif.json 'data.opsagent.change.deny'
opa eval -d policies/rego -d policies/data -i call.json 'data.opsagent.authz.decision'
```

Approval routing by blast radius (`opsagent.approval`) comes after the POC.
