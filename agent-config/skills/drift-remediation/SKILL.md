---
name: drift-remediation
description: Resolve a drift finding (live state differs from Bicep) for a workload stack, either by changing the Bicep to accept an intended change or by leaving the code so the next deploy restores it.
---

# Drift remediation

Input: a finding with the resource, the property path, the live value and the Bicep value
(an issue filed by the nightly scan, `opsagent scan`).

1. Decide which side is right. Ask drift_compliance who changed the resource and when
   (Resource Graph change history). Live changes made by hand to fix an incident are often
   meant to stay (the issue or a linked incident says so); changes with no trace are not.
2. **Code is right** (unintended change): no Bicep edit. Call `redeploy_stack` for the
   workload and environment: the pipeline redeploys main, which restores it, and reports on
   the issue. A class `missing` resource is restored the same way.
3. **Live is right** (intended change): change the parameter or property in Bicep so the
   template matches live. Environment-specific values go in that environment's
   `.bicepparam` only.
4. Never "fix" noise: properties the platform sets (timestamps, provisioning state, default
   values the API echoes back) are expected noise, not drift.
5. The verifier's what-if must show only the intended property change for that resource;
   anything else means the edit is wrong.
6. In the PR intent (or the redeploy reason), state which side was kept and why, with the
   change-history evidence. Class `unknown` findings are never fixed automatically: explain
   and stop.
