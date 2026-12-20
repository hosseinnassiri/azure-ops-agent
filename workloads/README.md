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
  prd.bicepparam
```

Resource groups, deploy identities, app identities and role assignments are created by vending
(`infra/vending`, from `landing-zone.bicepparam`), not by the workload template, so a workload
deploy never needs rights to assign roles. Workloads deploy through `deploy-workloads`.

To remove a workload, run the `decommission-workload` workflow (it deletes the stacks, the
landing zone and the GitHub environments; deleting the folder alone removes nothing in Azure),
then delete the folder in a PR.

pilot, refdata and docjobs were removed on 2026-12-20 to make room for the M9 AKS lab. Their
folders, app code included, are on the tag `workloads-archive-2026-12`
(`git checkout workloads-archive-2026-12 -- workloads/<name>` to bring one back, then vend and
deploy it again). pilot's Bicep is kept as the agent's reference template in
`infra/templates/workload-reference/`.
