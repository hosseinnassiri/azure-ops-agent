# Policies (OPA / Rego)

Principles as code. Each rule set says what it enforces and why; CODEOWNERS review every change.

| Package | Input | Enforced at | Rules |
| --- | --- | --- | --- |
| `opsagent.authz` | tool call (run, tool, target, context) | agent middleware, before every tool call | allow-list of tools; `sandbox_deploy` only to sandbox; PRs to test and prod blocked in the POC; PRs, deletes and new subscriptions need approval; token budget |
| `opsagent.change` | compiled ARM JSON (`bicep build`) | CI and the verifier | AVM modules only, unless excepted |
| `opsagent.change` | what-if JSON (`--no-pretty-print`) | deploy workflow and the verifier | required tags, allowed regions, no public network access on data services, deletes need the `allow-delete` label |

Data:
- `data/config.yaml`: allowed regions (Canada Central), required tags, private-only types.
- `data/exceptions.yaml`: raw resources allowed by exception, each with a reason and approver.

```bash
opa test policies/rego policies/data -v
opa eval -d policies/rego -d policies/data -i whatif.json 'data.opsagent.change.deny'
opa eval -d policies/rego -d policies/data -i call.json 'data.opsagent.authz.decision'
```

Approval routing by blast radius (`opsagent.approval`) comes after the POC.
