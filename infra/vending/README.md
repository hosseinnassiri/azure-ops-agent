# Workload landing zone vending (M4)

One workload landing zone per file: `workloads/<name>/landing-zone.bicepparam`, using
`main.bicep` here. `deploy-vending` deploys each as the subscription Deployment Stack
`stk-lz-<name>` with `id-vend`, after one approval on the GitHub `vend` environment.

```
 workloads/shop/landing-zone.bicepparam   (agent PR, under workloads/)
        │  CI: build, lint, opsagent.vending rules (scripts/check-bicep.sh)
        │  sandbox: one environment's module in rg-sandbox (opsagent-lz-sandbox)
        ▼
 deploy-vending (vend, approval) ── what-if + change policy on the PR, then stk-lz-shop
        │
        ├─ rg-shop-<env>             tags workload/environment/owner/costCenter/managedBy
        │   ├─ id-shop-<env>         app identity + data-plane roles on the group
        │   ├─ vnet-shop-<env>       optional: /24 from 10.100.0.0/16, snet-apps /25, snet-pe /27
        │   └─ opsagent-lz-cost-guard  policy: Not allowed resource types
        ├─ id-deploy-shop-<env>      in rg-opsagent-identity, OIDC for GitHub env shop-<env>,
        │                            Contributor on rg-shop-<env>
        └─ budget-shop-<env>         monthly, alerts at 50/80/100%
        ▼
 GitHub environments shop-<env> get AZURE_CLIENT_ID (deploy-vending with the
 OPSAGENT_GITHUB_ADMIN_TOKEN secret, or scripts/bootstrap-github.sh)
        ▼
 deploy-workloads deploys workloads/shop/main.bicep + <env>.bicepparam (dev, test, prod)
```

## Limits

Set in `policies/data/config.yaml` (`vending`), checked by `policies/rego/opsagent/vending` in
CI, in the agent's sandbox and in `deploy-vending`. Only humans change them.

| Limit | Value |
| --- | --- |
| Environments | dev, test, prod |
| Budget per environment | 1 to 25 a month |
| All landing zone budgets together | at most 40 (50 credit minus the sandbox's 10) |
| VNet ranges | one /24 per environment from 10.100.0.0/16, no overlaps |
| App identity roles | Key Vault Secrets User, Key Vault Crypto User, AcrPull, Monitoring Metrics Publisher, Storage Blob Data Contributor |
| Cost guard | VMs, scale sets, AKS, Azure Firewall, Application Gateway, VPN/ER gateways, NAT Gateway, Bastion always denied |

`id-vend`'s RBAC Administrator role carries an ABAC condition (`infra/bootstrap`): it can only
grant the roles above plus Reader and Contributor, and only to service principals.

## Behaviour to know

- Stacks use `actionOnUnmanage: detachAll`: dropping an environment from a file leaves its
  resources in place. Removing a landing zone is a human job.
- A new budget must start in the current month; `deploy-vending` reads an existing budget's
  start date and keeps it.
- The agent is Reader outside `rg-sandbox`, so its sandbox check deploys only
  `modules/environment.bicep` (identity, roles it may grant there, VNet) as `stk-sbx-<runId>`.
  The subscription what-if runs in the pull request.
- refapi's landing zone was made by `infra/bootstrap` before M4; `landing-zone.bicepparam`
  uses the same names, so the first vend adopts it (role assignment names are deterministic).
