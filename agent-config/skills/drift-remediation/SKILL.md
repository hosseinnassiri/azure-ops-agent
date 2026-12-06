---
name: drift-remediation
description: Resolve a drift finding (live state differs from Bicep) for a workload stack, either by changing the Bicep to accept an intended change or by leaving the code so the next deploy restores it.
---

# Drift remediation

Input: a finding with the resource, the property path, the live value and the Bicep value
(from a what-if against the stack, or an issue filed by the drift job).

1. Decide which side is right. Read the issue, the activity log evidence and any linked
   request. Live changes made by hand to fix an incident are often meant to stay; changes
   with no trace are not.
2. **Code is right** (unintended change): no Bicep edit is needed; the next deploy of the
   stack restores it. Say so, and do not open a PR just to redeploy unless asked.
3. **Live is right** (intended change): change the parameter or property in Bicep so the
   template matches live. Environment-specific values go in that environment's
   `.bicepparam` only.
4. Never "fix" noise: properties the platform sets (timestamps, provisioning state, default
   values the API echoes back) are expected noise, not drift.
5. The verifier's what-if must show only the intended property change for that resource;
   anything else means the edit is wrong.
6. In the PR intent, link the finding and state which side was kept and why.
