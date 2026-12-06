# Workloads

Workload Bicep the agent owns, one folder per workload. Each environment is its own resource
group, `rg-<workload>-<env>`, holding one resource-group Deployment Stack, `stk-<workload>-<env>`,
deployed by that environment's identity `id-deploy-<workload>-<env>` (Contributor on that group
only).

```
workloads/<workload>/
  landing-zone.bicepparam  # the landing zone (infra/vending), deployed by deploy-vending
  main.bicep          # AVM modules only (policies/rego/opsagent/change/avm_only.rego)
  dev.bicepparam      # one params file per environment
  test.bicepparam
  prod.bicepparam
```

Resource groups, deploy identities, app identities and role assignments are created by vending
(`infra/vending`, from `landing-zone.bicepparam`), not by the workload template, so a workload
deploy never needs rights to assign roles. A workload with its own workflow (refapi:
`deploy-refapi`) deploys there; every other workload deploys through `deploy-workloads`.

`refapi/` is the POC's reference workload. See `refapi/README.md`.
