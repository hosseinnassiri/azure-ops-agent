# Workloads

Workload Bicep the agent owns, one folder per workload, deployed as one subscription-scope
Deployment Stack per environment (`stk-<workload>-<env>`).

```
workloads/<workload>/
  main.bicep          # AVM modules only (policies/rego/opsagent/change/avm_only.rego)
  dev.bicepparam      # one params file per environment
  test.bicepparam
  prod.bicepparam
```

`pilot/` is a placeholder until the pilot workload is chosen (open decision). It deploys a
resource group, a managed identity and a private Key Vault so the pipeline, policies and
stack flow can be exercised end to end. Replace its contents with the real pilot in week 1.
