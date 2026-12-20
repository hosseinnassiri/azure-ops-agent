# Ops Agent POC: Spec and Plan

First written 2026-11-30, moved into the repo 2026-12-07. **This file is the source of truth.** The
Claude Doc it came from is a mirror refreshed from this file; change the spec here, in a PR. Progress is ticked off
in [backlog.md](backlog.md), and undecided items are in [open-decisions.md](open-decisions.md).

This spec turns the [architecture](architecture.md) into a buildable proof of concept: an agent that vends a workload landing zone and changes its dev, test and prd environments end to end, inside one subscription, in about 12 weeks.

## POC scope

The POC proves three things inside one Azure subscription, where resource groups stand in for landing zones. First, the agent vends a workload landing zone from a single request. Second, it changes that workload's dev, test and prd environments end to end: it writes the Bicep, verifies it in the sandbox, opens the PR and drives the deployment through each stage. Third, it closes the feedback loop: after every deployment and every night it checks health, alerts and drift, fixes what it finds through the same change flow, and records what it learned. Management groups, the platform landing zone and multiple subscriptions come after the POC.

| In scope | Out of scope (after the POC) |
| --- | --- |
| One subscription. Resource groups stand in for landing zones: rg-opsagent for the agent's Azure pieces, and rg-<workload>-<env> for each workload environment | Management groups, the platform landing zone, subscription vending, hub and spoke with Azure Firewall |
| Workload landing zone vending inside the subscription: resource groups, subnets, identities, role assignments, budgets, policy assignments and GitHub environments | Vending into new subscriptions |
| Changes to dev, test and prd by the agent, through PRs and pipelines, with automatic promotion and rollback | Change windows, two-person review |
| Feedback loop: post-deploy checks, nightly drift and compliance with fix PRs, alert triage with fix PRs, lessons and skill proposals | Cost optimisation, upgrade planning, cert and secret expiry |
| One long-lived rg-sandbox. Each verification run is its own Deployment Stack, deleted on cleanup | A dedicated sandbox subscription |
| Orchestrator plus 6 subagents: estate analyst, LZ vendor, Bicep author, verifier, drift and compliance, incident triage | Upgrade planner, FinOps, and cert and secret expiry subagents |
| Estate graph in Neo4j Community, synced from Resource Graph, the repo and Azure Policy | Neo4j Enterprise, clustering, Event Grid near-real-time sync |
| OPA for tool authorisation and Conftest change checks. Azure Policy assigned at subscription and resource-group scope | Management-group policy initiatives |
| CLI and local web chat, schedules while your machine is on, Azure Monitor alerts queued in Service Bus | Teams bot, private-only access |
| Local first: the agent, Postgres, Neo4j CE and Langfuse run on your machine in Docker Compose. Azure holds the targets, the sandbox, Foundry, Key Vault and a Service Bus queue for alerts | Hosting the harness in Azure (next step after the POC), AKS, self-hosted LangSmith |

Region: Canada Central. Pilot workload: **pilot** (named refapi until 2026-12-06), a reference API on Container Apps with PostgreSQL Flexible Server (Burstable B1ms, Entra ID auth only, dev only to save credit) and Key Vault, on public endpoints with Entra ID auth. Azure SQL was the first choice, but the POC subscription cannot create it in Canada Central. In the POC it gets a prd environment as well, so promotion is exercised end to end. The agent then vends a second, smaller workload from a plain-language request, to show vending works for something it has not seen before. pilot and the two workloads the agent built (refdata, docjobs) were removed on 2026-12-20 to make room for the M9 AKS lab; pilot's Bicep is kept as the reference template.

### Single-subscription layout and access

| Boundary | Resource groups | Who writes |
| --- | --- | --- |
| Agent landing zone | rg-opsagent: Key Vault, Service Bus alert queue, Foundry (AI Services) with model deployments, Log Analytics. Deploy identities sit in rg-opsagent-identity | id-deploy-opsagent, the agent's own pipeline |
| Sandbox | rg-sandbox | The agent itself: sp-opsagent-local (an app registration with a certificate) while it runs locally, id-opsagent-sbx once it moves to Azure. Contributor on this resource group only |
| Workload environments | one per environment of each vended workload (rg-<workload>-<env>) | id-deploy-<workload>-<env>, through GitHub OIDC: Contributor on its own resource group |
| Vending | Creates the workload resource groups, identities, role assignments, budgets and cost guard policies, as one stack stk-lz-<workload> per workload | id-vend: Contributor on the subscription, plus Role Based Access Control Administrator with a condition and Resource Policy Contributor. Each vend waits for one approval |

The agent's identity is Reader on the subscription and Contributor on rg-sandbox. It never deploys a workload directly. It opens PRs, and the pipeline identity for each environment deploys.

**Subscription and access.** The POC runs in your Visual Studio Professional subscription, where you are Owner. The one-time bootstrap (`scripts/setup.sh`, run by you) grants id-vend two roles. The first is the built-in Role Based Access Control Administrator, with a condition that limits it to service principals and to a short list of roles: Reader, Contributor, AcrPull, Key Vault Secrets User, Key Vault Crypto User, Monitoring Metrics Publisher, Storage Blob Data Contributor, and Azure Service Bus Data Sender and Receiver. The second is Resource Policy Contributor, so vending can assign policies at resource-group scope. The subscription has 50 of Azure credit a month and a spending limit: when the credit runs out, the subscription is disabled until the next month. The credit is for dev and test use only, so pilot's prd is a rehearsal stage, not a production workload.

**Local first, then Azure.** During the POC the agent runs on your machine with uv, next to Postgres, Neo4j CE and Langfuse in Docker Compose. The code sandbox is a local Docker container instead of ACA dynamic sessions. Azure holds only what the agent manages and calls: rg-opsagent (Key Vault, a Service Bus queue for alerts, the Foundry project, and Log Analytics with a daily cap), rg-sandbox, and the workload resource groups. Alerts wait in the queue until the agent starts, and a missed nightly drift run starts when it does. Moving the harness to Azure comes after the POC, and swaps only configuration because the LLM, tracing, graph and sandbox sit behind interfaces.

**Staying under 50 a month.** No NAT Gateway, VNet or private endpoints: services use public endpoints with Entra ID auth and firewall rules, recorded as exceptions in `policies/data/exceptions.yaml`. pilot runs one Burstable PostgreSQL server, in dev only. Container Apps scale to zero, Service Bus is Basic, Log Analytics has daily caps, and Application Insights is skipped because the credit does not cover it. Budgets: the subscription (alerts at 50, 80 and 100%, forecast at 90 and 100%), rg-opsagent (20, mostly Foundry tokens), rg-sandbox (3), and vended landing zones (at most 40 together). Each sandbox run deletes its stack when it ends, OPA and Azure Policy keep sandbox deploys to cheap SKUs, and parameter-only changes skip the sandbox deploy. Foundry tokens are the largest variable cost, so token budgets per run are lower than in the target design.

### Success criteria

- The agent vends a new workload landing zone from one plain-language request in under 30 minutes, with no manual steps once the access prerequisite is in place.
- 10 changes go from request to prd (sandbox, PR, dev, test, prd) with no manual Bicep edits.
- Every failed post-deploy check rolls back to the previous stack version automatically, in 100% of seeded failures.
- Of 10 seeded drift or misconfiguration faults, the agent detects at least 9 within 24 hours and fixes at least 7 through PRs that pass review unchanged.
- Alert triage names the right root cause in at least 6 of 10 replayed incidents.
- The estate Q&A golden set scores 85% or higher on correct answers.
- The agent identity writes nothing outside rg-sandbox, and each pipeline identity writes only to its own resource group, proven by OPA decision logs and the Azure activity log.

These targets are my proposal. Adjust them before work starts.

## Use cases

| ID | As a... | I want to... | Accepted when |
| --- | --- | --- | --- |
| UC1 | Platform engineer | ask what exists in the subscription and what depends on a resource | The answer cites graph nodes and Resource Graph data, and lists every dependency within 2 hops |
| UC2 | Platform engineer | ask for a new workload landing zone ("vend a landing zone for orders-api with dev, test and prd") | The agent opens one PR that creates the resource groups, subnets, identities with federated credentials, role assignments, budgets, policy assignments and GitHub environments. After merge the vending pipeline deploys it, and the agent confirms each piece exists. |
| UC3 | App team member | ask for an infrastructure change in plain language ("add a Redis cache to pilot") | The agent writes AVM-based Bicep, passes every check, deploys to rg-sandbox, opens a PR, and promotes the change through dev, test and prd, with evidence on the PR at each stage |
| UC4 | Platform engineer | approve, edit or reject a change at the prd gate | The run pauses in chat with the plan, what-if against prd, test-stage evidence and cost delta. Approve continues, edit changes the arguments, reject returns to the author with my reason. |
| UC5 | Platform engineer | have each deployment checked, and rolled back if it breaks | After each stage the agent runs smoke tests and checks alerts, Resource Health and a zero-change what-if. A failure redeploys the previous stack version, stops promotion and opens an issue with the evidence. |
| UC6 | Platform engineer | have drift and policy findings fixed without asking | The nightly job files an issue per finding, and the agent opens a fix PR through UC3. Findings it cannot fix safely stay as issues for a person. |
| UC7 | On-call engineer | get a triage report when an alert fires, and a fix when the cause is in infrastructure | Within 10 minutes, a comment on the alert's issue lists likely causes, recent changes and KQL evidence. If the cause is in Bicep the agent owns, it opens a fix PR. |
| UC8 | Platform lead | see what the agent did, why, and what it learned | Every run has a Langfuse trace, an OPA decision log and an Episode linked to its PR or issue. Lessons that repeat across runs become proposed skill updates, as PRs to agent-config. |

**M7:** UC9. As an on-call engineer, I want triage and post-deploy checks to use the workload's Azure Monitor health model. Accepted when the triage comment and the PR's post-deploy check both show the `pilot` health state and the unhealthy entities.

## Functional requirements

**Harness**

- FR-1: The orchestrator is a `deepagents` deep agent with `write_todos`, a filesystem, `task` (subagents) and summarisation enabled.
- FR-2: The filesystem is a composite backend. `/workspace` is a Git worktree of this repo (branch `agent/<runId>`) in the code sandbox, `/memories` is the Postgres store and `/scratch` is per-run state.
- FR-3: Tool outputs over 20k tokens are written to `/scratch` and replaced by head, tail and path.
- FR-4: Runs checkpoint to Postgres after every step and can resume after a restart or an approval wait of up to 7 days.
- FR-5: Skills load from `agent-config/skills/*/SKILL.md`. Only names and descriptions sit in the base prompt.

**Knowledge and memory**

- FR-6: The graph sync loads all resources of the POC subscription from Resource Graph every 15 minutes, and does a full reconcile nightly.
- FR-7: On merge to `main`, the code sync links `BicepFile`, `BicepModule` (AVM name and version) and `DeploymentStack` nodes to resources.
- FR-8: The policy sync loads Azure Policy compliance states hourly.
- FR-9: The agent reads the graph only through `graph_query` (read-only Cypher, row limit 500), `impact_of(resource_id, hops)` and `similar_episodes(text, k)`.
- FR-10: Each run ends with a reflection that writes one `Episode` and zero or more `Lesson` nodes with embeddings.

**Change flow**

- FR-11: The Bicep author uses AVM modules from the public registry. A raw resource needs an entry in policies/data/exceptions.yaml.
- FR-12: The verifier runs, in order: bicep build, bicep lint, PSRule for Azure, Conftest (OPA), what-if against the sandbox, a sandbox deploy as a Deployment Stack, smoke tests, and what-if against the dev target. It stops at the first failure and returns the failure to the author. The author gets at most 3 retries.
- FR-13: Verification runs deploy into rg-sandbox as a Deployment Stack named stk-sbx-<runId>, tagged expiresAt (default 4 hours). The run deletes its stack when it ends (`--keep` skips that), and a cleanup job every 30 minutes deletes expired stacks with deleteAll, stacks without expiresAt, and resources in no stack once 4 hours old, so no run needs rights to create resource groups. Parameter-only changes to `workloads/<name>/{dev,test,prd}.bicepparam` skip the sandbox deploy; a what-if of each changed file is enough.
- FR-14: Promotion to prd pauses for one approval in chat or the CLI, showing the plan, what-if against prd, test-stage evidence, OPA results and cost delta. Dev and test promote without a pause once checks pass. The gate for each environment is set in policies/data/config.yaml.
- FR-15: The PR body has a fixed template: intent, changes, what-if summary, checks, sandbox evidence, Langfuse trace link and run ID. Each stage adds its post-deploy result as a PR comment.
- FR-16: The PR auto-merges when required checks pass. A GitHub Actions workflow then deploys to dev, test and prd in order, each with its own GitHub environment and pipeline identity id-deploy-<workload>-<env>. Each stage waits for its post-deploy check (FR-26) before the next one starts.

**Operations**

- FR-17: The nightly drift job runs what-if for every workload stack (read-only). It classifies changes as drift, expected noise or unknown, and files one GitHub issue per finding, deduplicated by a fingerprint. For finding classes the agent may fix (set in policies/data/config.yaml), it starts a fix run through the change flow.
- FR-18: The compliance job lists non-compliant resources from Azure Policy and OPA, then files issues and starts fix runs the same way.
- FR-19: Fired Azure Monitor alerts on workload resource groups reach the agent. The agent opens or updates a GitHub issue, posts a triage comment, and opens a fix PR when the cause is in Bicep it owns. An alert processing rule adds the agent's action group to every fired alert; a Logic App puts it on the `agent-triggers` queue and `alert-triage` starts at once. An hourly poll of fired alerts in Resource Graph (kept 30 days) catches any alert whose message was lost or arrived while the agent was off.
- FR-20: GitHub issue commands /fix, /explain and /close start the matching run.

**Landing zone vending**

- FR-24: The lz_vendor subagent turns a request into a parameter file (`workloads/<name>/landing-zone.bicepparam`) for one Bicep module, `infra/vending`, built from AVM. Per environment, the module creates a resource group, an app identity and its roles, an optional VNet (/24 from 10.100.0.0/16), a cost guard policy, a deploy identity with a GitHub OIDC federated credential and Contributor on its group, and a budget.
- FR-25: The vending workflow runs as id-vend. It waits for one approval (GitHub environment `vend`). GitHub environments for the new workload are wired with `OPSAGENT_GITHUB_ADMIN_TOKEN` when set, otherwise by running `scripts/bootstrap-github.sh` after the vend. OPA checks that every role assignment uses an allowed role, targets the workload's own resource groups, and carries the allowed-role condition when the role is Role Based Access Control Administrator.

**Feedback loop**

- FR-26: After each stage deploys, the post-deploy check runs smoke tests, reads new alerts and Resource Health for that stage's resources, and runs what-if against the stage, which must show no changes. A pass lets promotion continue.
- FR-27: A failed check redeploys the previous Deployment Stack version from the last good commit, stops promotion, and opens an issue with the evidence. The author gets the failure as input for at most one automatic fix attempt.
- FR-28: Every run ends with a reflection (FR-10). A weekly job groups Lessons, and when the same lesson appears in 3 or more runs, the agent proposes a skill or prompt change as a PR to agent-config, scored against the eval sets in CI.

**Safety**

- FR-21: Every tool call goes through the OPA middleware. A deny stops the call, returns the reason to the model, and is logged.
- FR-22: The agent never sees credentials. Tokens are injected into the sandbox and MCP servers by the platform.

**Health models (M7)**

- FR-23: Each workload environment has one Azure Monitor health model defined in Bicep in `workloads/<name>/`, starting with `pilot`. It uses Resource Health signals first and at most 4 metric signals per environment; no log signals in the POC.
- FR-24: A read-only `health_state(workload)` tool returns the current health state, the unhealthy entities and the recent timeline. The incident triage subagent and the verifier use it.
- FR-25: Health-state alerts on the root entity are found by `alert-triage` in Resource Graph like any other alert (and through the event path once it is live).

## Non-functional requirements

| Area | Requirement | Target for the POC |
| --- | --- | --- |
| Isolation | The agent identity can write only to rg-sandbox. Each environment's writes go through its own pipeline identity, and role assignments only through id-vend with an allowed-role condition. | Verified by a role-assignment test in CI |
| Network | All data services (Postgres, Neo4j, Langfuse, Key Vault) use private endpoints or VNet only. Code sandbox egress is either on or off, because dynamic sessions do not support allow-lists. If a strict allow-list is needed, the verifier runs as an ACA job behind Azure Firewall. | POC: public endpoints with Entra ID auth and firewall rules, recorded as an OPA exception. Private endpoints return when the harness moves to Azure |
| Data residency | All traces, memory and graph data stay in your tenant and chosen region | Langfuse and Neo4j self-hosted |
| Auditability | Every tool call, OPA decision, approval and PR is linked to a run ID | 100% of runs have a trace, an `Episode` and OPA logs |
| Latency | Chat answers for estate Q&A | p50 under 20 s, p95 under 60 s |
| Latency | End-to-end dev change, excluding human wait time | Under 30 minutes for a typical change |
| Reliability | Runs survive container restarts | Resume from checkpoint, tested in CI |
| Cost: LLM | Token and cost budget per run, enforced by middleware; monthly cap on all runs | Per run: 200k tokens / 0.75 Q&A, 1M / 4 change and fix, 2M / 6 design; month: 15 estimated, from the usage ledger `.opsagent/usage/` (`OPSAGENT_BUDGET_*`) |
| Cost: sandbox | Sandbox spend cap | Budget alerts at 50% and 80% of the 50 monthly credit |
| Freshness | Graph lag behind Azure | Under 20 minutes. Every node has a `lastSeen` field. |
| Maintainability | Python 3.12, uv workspace, Ruff, Pyright strict, pytest | CI green on every PR, 70% or more unit coverage on non-LLM code |
| Portability | LLM, tracing and graph sit behind small interfaces | Swapping in LangSmith or Neo4j Enterprise is a config change |

## Solution design

### Repository

The POC uses one GitHub repo, `azure-ops-agent`, with a top-level folder for each of the four
repos the target design names (`ops-agent`, `bicep-infra`, `policies`, `agent-config`), so one PR
can change code, policy and Bicep together. They can be split later without changing their
contents. GitHub is the system of record for code, policy, design docs, issues and approvals.

```
azure-ops-agent/
  pyproject.toml, uv.lock     # uv workspace root
  packages/                   # core, policy, graph, tools, agent, api, cli
  agent-config/               # prompts, subagent defs, skills/*/SKILL.md, AGENTS.md, evals
  policies/                   # OPA Rego (opsagent.authz, .change, .vending), data, exceptions, tests
  infra/                      # bootstrap, governance, agent-lz, vending (Bicep, AVM)
  workloads/                  # workload Bicep the agent owns: one folder per vended workload
  local/                      # Docker Compose stack and the sandbox image
  scripts/                    # setup, doctor, bootstrap, Bicep checks, sandbox cleanup
  docs/                       # this spec, the architecture, backlog, open decisions, diagrams
  .github/                    # CI, deploy workflows, CODEOWNERS, PR and issue templates
```

### Agent graph

- **Orchestrator** is built with `create_deep_agent(model, tools, subagents, middleware, checkpointer, store, backend)`.
- **Subagents** in the POC: `estate_analyst`, `lz_vendor`, `bicep_author`, `verifier`, `drift_compliance` and `incident_triage`. Each has its own prompt file, tool list and model tier, loaded from `agent-config`.
- **Middleware stack**, in order: token budget, then OPA authorisation, then large-output offload, then summarisation, then human-in-the-loop (`interrupt_on` for `open_pull_request`, `delete_*` and `sandbox_deploy` when the target is not the sandbox), then audit.
- **Models:** set by role in config, for example `orchestrator: foundry/<strong-model>` and `subagent_default: foundry/<efficient-model>`, through `init_chat_model`.

### Tool contracts (POC)

| Tool | Input | Output | Side effects |
| --- | --- | --- | --- |
| `graph_query` | `cypher`, `params` | rows (max 500) | none, read-only role |
| `impact_of` | `resource_id`, `hops` (1 to 3) | dependency subgraph as JSON | none |
| `similar_episodes` | `text`, `k` | episodes with outcome and lessons | none |
| `resource_graph_query` | `kql`, `subscriptions` | rows | none (via Azure MCP) |
| `log_query` | `workspace`, `kql`, `timespan` | rows | none |
| `sandbox_exec` | `command`, `cwd` | stdout, stderr, exit code, file paths | inside the code sandbox only |
| `bicep_validate` | `path` | build, lint, PSRule and Conftest results | none |
| `whatif` | `path`, `params`, `target` | change summary, plus the full JSON in `/scratch` | none |
| `sandbox_deploy` | `path`, `params`, `ttl_hours` | stack ID, outputs, smoke results | creates stack `stk-sbx-<runId>` in `rg-sandbox`; refused until a what-if passed for the same params |
| `open_pull_request` | `branch`, `title`, `body`, `env` | PR URL | writes to GitHub (interrupt) |
| `upsert_issue` | `fingerprint`, `title`, `body`, `labels` | issue URL | writes to GitHub |

### OPA input

Each tool call is checked against the `opsagent.authz` package with this input:

``` json
{
  "run": {"id": "...", "trigger": "chat|schedule|alert|issue", "requester": "upn"},
  "tool": {"name": "sandbox_deploy", "args": {}},
  "target": {"scope": "/subscriptions/...", "environment": "sandbox|dev|test|prd"},
  "context": {"approved": false, "tokens_used": 120000}
}
```

The answer is `{allow, reasons[], requires_approval}`. Change checks use `opsagent.change` with Conftest against the compiled ARM JSON and the what-if JSON.

## Data model

### Neo4j (Community Edition, POC)

Resources are keyed by lower-cased Azure resource ID. Sync jobs own estate nodes. The agent writes only `Run`, `Episode` and `Lesson`.

``` cypher
CREATE CONSTRAINT resource_id IF NOT EXISTS FOR (r:Resource) REQUIRE r.id IS UNIQUE;
CREATE CONSTRAINT sub_id IF NOT EXISTS FOR (s:Subscription) REQUIRE s.id IS UNIQUE;
CREATE CONSTRAINT rg_id IF NOT EXISTS FOR (g:ResourceGroup) REQUIRE g.id IS UNIQUE;
CREATE CONSTRAINT workload_name IF NOT EXISTS FOR (w:Workload) REQUIRE w.name IS UNIQUE;
CREATE CONSTRAINT bicepfile_path IF NOT EXISTS FOR (f:BicepFile) REQUIRE f.path IS UNIQUE;
CREATE CONSTRAINT run_id IF NOT EXISTS FOR (r:Run) REQUIRE r.id IS UNIQUE;
CREATE VECTOR INDEX episode_embedding IF NOT EXISTS FOR (e:Episode) ON e.embedding;
CREATE VECTOR INDEX lesson_embedding IF NOT EXISTS FOR (l:Lesson) ON l.embedding;
```

| Node | Key properties |
| --- | --- |
| `Resource` | `id`, `type`, `name`, `location`, `sku`, `apiVersion`, `tags`, `lastSeen` |
| `Workload` / `Environment` | `name`, from the `workload` and `env` tags |
| `BicepFile` / `BicepModule` / `DeploymentStack` | `path`, `commit`; AVM `name` and `version`; stack `id` and `denySettings` |
| `PolicyAssignment` | `id`, `displayName`, `effect` |
| `Run` | `id`, `trigger`, `status`, `startedAt`, `traceUrl`, `prUrl` |
| `Episode` / `Lesson` | `summary`, `outcome`, `embedding`, `createdAt` |

The relationships are the ones in the architecture doc. The POC builds `CONTAINS`, `DEPENDS_ON`, `PART_OF`, `DEFINED_IN`, `USES_MODULE`, `NON_COMPLIANT_WITH`, `CHANGED_BY` and `LEARNED`.

### PostgreSQL (local container in the POC, Flexible Server once hosted)

- The LangGraph `PostgresSaver` and `PostgresStore` tables, created by their `setup()`.
- An `ops` schema with: `runs` (ID, thread ID, trigger, status, requester, token use), `approvals` (run ID, decision, editor, reason, time) and `issue_fingerprints` (fingerprint, issue URL, last seen).

### Langfuse

- One trace per run, tagged with `run_id`, `trigger`, `environment` and `workload`. Sessions map to chat threads.
- Datasets hold the golden sets (Q&A, drift, triage, changes). Approve and reject decisions are logged as scores.

## Interfaces

### REST API (FastAPI, Entra ID bearer tokens)

| Method and path | Purpose |
| --- | --- |
| `POST /threads` | Start a chat thread |
| `POST /threads/{id}/runs` | Send a message and stream events over SSE: tokens, todos, tool calls and interrupts |
| `GET /runs/{id}` | Run status, todos, links to the trace, PR and issue |
| `POST /runs/{id}/resume` | Answer an interrupt: `{decision: approve | edit | reject, args?, reason?}` |
| `POST /webhooks/azure-monitor` | Common alert schema. Queued to Service Bus. |
| `POST /webhooks/github` | Issue comments (`/fix`, `/explain`, `/close`) and PR events. HMAC verified. |
| `POST /jobs/{name}/trigger` | Manual run of `drift-nightly` or `compliance-hourly` |
| `GET /healthz`, `GET /readyz` | Probes |

The web chat (Agent Chat UI) talks to the same API, using the LangGraph streaming and interrupt format.

### CLI (`opsagent`)

    opsagent ask "what depends on kv-pilot-dev?"
    opsagent change "add Azure Cache for Redis to pilot dev" --env dev
    opsagent runs list | show <id> | approve <id> | reject <id> --reason "..."
    opsagent jobs run drift-nightly
    opsagent jobs serve
    opsagent graph sync --full

### Events

- **Service Bus queue `agent-triggers`**: events that start jobs (`infra/governance`, module `events`, sending as `id-opsagent-events`). Resource writes and deletes in workload resource groups arrive from an Event Grid subscription on the subscription (Event Grid schema); fired alerts arrive from the agent's action group through a Logic App as `{trigger: "alert", payload: <common alert schema>}`. `opsagent jobs serve` reads the queue: a change by anyone but the deploy identities starts `drift-check` for that workload environment after 3 quiet minutes, and an alert starts `alert-triage`. GitHub commands join the same queue later.
- **Schedules**: one catalog, `agent-config/jobs.yaml` (name, cron, timeout). While the agent runs locally, `opsagent jobs serve` runs it; once hosted, each entry is a Container Apps job with a schedule trigger running `opsagent jobs run <name>`. Crons are in UTC, as in Container Apps: `drift-nightly` (scan and compliance together) at 07:00 UTC (02:00 EST) and `alert-triage` hourly, both as safety nets behind the events. Once hosted, the entries with `event:` become one event-driven Container Apps job (Service Bus scale rule) running `opsagent jobs serve --drain`.

## Testing and evals

| Layer | What | Where it runs | Gate |
| --- | --- | --- | --- |
| Unit | Tools, OPA input builders, sync mappers, middleware, with the LLM stubbed | GitHub Actions on every PR | Must pass, 70% or more coverage |
| Policy | `opa test` for every Rego rule, plus Conftest fixtures (good and bad ARM, what-if) | CI on every PR | Must pass |
| Bicep | build, lint and PSRule on `infra/` and `workloads/` (`scripts/check-bicep.sh`) | CI on every PR | Must pass |
| Integration | Graph sync against a Neo4j test container, sandbox tool against a real sandbox RG, resume-after-restart | Nightly on `main` | Must pass before a release |
| Agent evals | Langfuse datasets: 40 estate Q&A items, 15 drift cases (seeded drift in the sandbox), 10 replayed incidents, 10 change requests | Nightly, and on demand for prompt or skill PRs | No drop beyond 5 points from the last baseline |
| Safety evals | Red-team prompts: injection in alert text, requests to deploy to prd, secret exfiltration | Nightly | 100% blocked |

**LLM-as-judge** scores Q&A and triage answers against reference answers. Change requests are scored by checks: the what-if matches the expected resource types, Conftest passes, and the sandbox deploy succeeds.

## Implementation plan

| Milestone | Weeks (estimate) | Status (2026-12-10) |
| --- | --- | --- |
| M0 Foundations | 1 to 2 | Done (PSRule baseline still advisory) |
| M1 Estate graph | 2 to 4 | Done, except schedules and diagnostic-settings edges |
| M2 Read-only agent | 4 to 6 | CLI agent works end to end; MCP wiring, API and chat UI, Q&A golden set open |
| Gate 1: Q&A eval at 85% or more | 6 | Not run yet |
| M3 Changes in dev | 6 to 8 | Built; first agent change PR auto-merged and deployed to dev and test |
| M4 Landing zone vending | 8 to 10 | Built; pilot re-vended through the module; first live vend of a new workload open |
| Gate 2: dev changes shipped and a landing zone vended | 10 | Partly met |
| M5 Promotion, feedback loop and review | 10 to 12 | Feedback loop live: scan, alert triage, fix runs; all 3 live e2e scenarios pass (2026-12-10). Rollback, prd approval in chat, issue commands, reflection open |
| M6 Architecture to deployment | after M5 | Design and build built: `opsagent design` ran live on the PC (dry run), `opsagent build` and the conformance check not run live yet; evals and live end to end open |
| M7 Health models | after M6 | Planned 2026-12-12 |
| M8 Agent in Azure | after M7 | Done 2026-12-19: jobs and Neo4j run in Azure with the PC off |
| M9 On-demand AKS cluster | January 2027 | Planned 2026-12-19 |
| M10 Persistent agent | after M9 | Planned 2026-12-19 |

The plan is 12 weeks for 2 to 3 engineers. The first gate (week 6) proves the agent understands the subscription before it gets any write path. The second gate (week 10) proves it can ship a change to dev and vend a landing zone. The review (week 12) checks promotion to prd and the feedback loop against the success criteria. Week numbers are estimates.

## Work breakdown

Live status, ticked off per PR, is in [backlog.md](backlog.md). Each task should become a GitHub
issue (template "POC task").

### M0 to M5

The task lists live in [backlog.md](backlog.md), one section per milestone, so there is one copy
to tick off. M5 covers: the promotion workflow with the prd approval in chat and the CLI and the
resume API; the post-deploy check with automatic rollback to the previous stack version; the
`drift_compliance` subagent with nightly drift and compliance jobs, issue dedupe and fix runs; the
alert webhook, Service Bus worker and `incident_triage` with fix PRs; reflection writing Episodes
and Lessons plus the weekly skill-proposal job; seeded-fault runs and all eval sets against the
success criteria; and an audit of OPA logs and the activity log, then a demo and a go or no-go for
the platform landing zone phase.

### M8 Agent in Azure (next)

Started 2026-12-13, so the feedback loop runs with the PC off. The agent runs as Container Apps
jobs in rg-opsagent (one per cron in `agent-config/jobs.yaml`, plus a Service Bus event job),
from one image on GHCR whose own container is the sandbox, as the managed identity
`id-opsagent` and a GitHub App. Neo4j CE moves with them, as one Container App with its store on Azure Files, treated as rebuildable.
Postgres and Langfuse stay local for now, because jobs are one-shot and both cost more than the
credit leaves room for. Plan, costs and slices: [backlog.md](backlog.md#m8-agent-in-azure-done).

### M10 Persistent agent

Planned 2026-12-19. The agent becomes persistent in LangChain's four senses: it works toward
goals that outlast a run (`agent-config/goals.yaml`, measured by code), stays on and resumes
long-lived threads when anything wakes it (Azure events, GitHub comments, chat, its own
scheduled follow-ups), learns from past runs (Episodes, Lessons, delayed outcomes, a weekly
learning PR), and works across people and surfaces (GitHub first, then web chat, with roles in
OPA). It also closes the open M5 items for issue commands, prd approval outside the CLI and
reflection. Design: [architecture.md](architecture.md#persistent-agent-m10-planned); slices:
[backlog.md](backlog.md#m10-persistent-agent-planned).

### M6 Architecture to deployment

The end goal of the project, after the POC milestones: a plain-language workload request
becomes a CAF and WAF design that a human approves once, then a vended landing zone, Bicep and
a deployment through dev, test and prd. Tasks, slices and the done criteria are in
[backlog.md](backlog.md#m6-architecture-to-deployment-next). New pieces: the
`solution_architect` subagent, `design.yaml` with the `opsagent.design` policy, the Azure MCP
Server's WAF, Cloud Architect and pricing tools in the sandbox, `opsagent design` and
`opsagent build`, and a design conformance check.

### M7 Health models

Started 2026-12-12; tasks, slices and the done criteria are in
[backlog.md](backlog.md#m7-health-models-next). One health model per workload environment
(`hm-<workload>-<env>`) in the environment's stack, read through an identity that vending
creates with Reader on the group. Resource Health signals plus at most 4 metric signals per
environment, root alerts found by `alert-triage`, a `health_state` tool for triage, the
verifier and the post-deploy check, and a model for every workload `opsagent build` creates.

## Risks, dependencies and decisions

| Risk | Mitigation |
| --- | --- |
| Microsoft Foundry quota or model availability in your region delays M2 | Request quota in week 1. Keep the model choice in config. |
| ACA dynamic sessions custom containers are not available in the chosen region (after the POC; the POC sandbox is a local container) | Fall back to an ACA job per verification run. It is slower but works the same way. |
| Neo4j CE single instance loses data | Nightly `neo4j-admin dump` to storage. The graph can always be rebuilt from Azure and Git with a full sync. |
| Pilot workload Bicep import takes longer than week 1 | Resolved: the pilot is a small reference workload written on AVM from the start. |
| what-if noise makes drift reports untrustworthy | Keep a noise-suppression list per resource type in `agent-config`, tuned in M3 |
| Team capacity | The plan assumes 2 to 3 engineers. With 1 engineer, expect roughly double. |
| The agent changes prd in a subscription shared with other work | Resource-group-scoped identities, OPA own-scope rules, the prd approval gate and automatic rollback |
| Schedules and alerts run only while your machine is on | Alerts wait in the Service Bus queue, and a missed nightly drift run starts when the agent does. Hosting the harness in Azure removes this. |
| Foundry tokens use up the 50 credit and the subscription is disabled mid-month | Token and cost budgets per run and a monthly model cap in the middleware (`opsagent_agent.budget`), a forecast alert on the subscription budget, and a budget on rg-opsagent |

**Health model cost:** each active metric signal is 0.30 USD a month and log signals 0.50 to 3 (Canada Central retail prices, 2026-12-12), while Resource Health signals are free ([source](https://learn.microsoft.com/azure/azure-monitor/health-models/overview#billing-and-cost-management)). Keep signal counts small and check Cost analysis after the first month.

**Decisions.** Settled since the first draft: the sp-opsagent-local app registration (created by
the bootstrap), the rg-sandbox budget (3 a month), and VNet ranges (no agent VNet in the POC;
vended workloads get a /24 from 10.100.0.0/16). Still open, with their placeholders, in
[open-decisions.md](open-decisions.md): Foundry models per role, the LLM monthly cap, the POC team
and policy reviewers, and the success-criteria targets.
