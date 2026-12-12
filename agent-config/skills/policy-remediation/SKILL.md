---
name: policy-remediation
description: Fix a policy finding on a workload (missing tags, region not allowed, public network access, raw non-AVM resource) by changing the workload's Bicep.
---

# Policy remediation

1. Identify the rule: Azure Policy assignment name or the OPA message
   (`policies/rego/opsagent/change`). Read the rule and `policies/data/config.yaml`; never
   edit them (agent PRs may only change `workloads/`).
2. Common fixes:
   - **Tags**: add the missing key to the `tags` parameter in each `.bicepparam`, or to
     `allTags` in the template if it is derived (workload, environment).
   - **Resource group tags** (the finding's resource is `rg-<workload>-<env>` itself): the
     landing zone stack `stk-lz-<workload>` sets them, from `landing-zone.bicepparam` and
     the pipeline's owner and cost center. If that file is right, the tag was removed by
     hand: call `restore_landing_zone` (no pull request). deploy-vending waits for one
     approval; the next scan closes the issue.
   - **Region**: use `location` from the resource group; never hard-code a region.
   - **Public network access**: set `publicNetworkAccess: 'Disabled'` where the service
     allows it. If the workload needs public access (POC: no private endpoints), the only
     fix is an exception in `policies/data/exceptions.yaml`, which a human adds: report it
     and stop.
   - **Raw resource**: replace it with the AVM module of the same type; if none exists, a
     human must approve an exception.
3. Run `bicep_validate`; its policy step must pass with no denies.
4. The verifier's what-if should show updates only (tags, properties), no replace.
