<!-- Template for PRs opened by Ops Agent (FR-15). Every section is required.
     opsagent_tools.change.PR_TEMPLATE renders the same sections; keep the two in step. -->
## Intent
<!-- The request in one or two sentences, and who asked. -->

## Changes
<!-- Files changed and AVM modules/versions used. Flag any policy exception. -->

## What-if summary
<!-- Creates / modifies / deletes, per resource type. Deletes and replaces called out. -->

## Checks
| Check | Result |
| --- | --- |
| bicep build | |
| bicep lint | |
| PSRule for Azure | |
| Conftest (OPA) | |
| What-if (sandbox) | |
| Sandbox deploy + smoke tests | |
| What-if (dev, test) | posted on this PR by the deploy-workloads pipeline |

## Sandbox evidence
<!-- stk-sbx-<runId> in rg-sandbox, stack ID, expiry, smoke test output. -->

## Trace
- Run ID:
- Langfuse trace:
