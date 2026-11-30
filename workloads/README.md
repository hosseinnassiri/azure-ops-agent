# Workloads

Workload Bicep the agent owns, one folder per workload, deployed as one subscription-scope
Deployment Stack per environment (`stk-<workload>-<env>`).

```
workloads/<workload>/
  main.bicep          # AVM modules only (policies/rego/opsagent/change/avm_only.rego)
  dev.bicepparam      # one params file per environment
  test.bicepparam
```

`pilot/` holds the POC pilot, the **refapi** reference workload. See `pilot/README.md`.
