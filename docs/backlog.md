# Backlog

From the POC work breakdown (spec and plan, rewritten 2026-12-05 for one subscription and a
local-first agent). Each line should become a GitHub issue (template "POC task"). One thread
and one PR per milestone (or per two or three tasks), each PR green on CI before the next.

## M0 Foundations (weeks 1 to 2)

- [x] Monorepo, uv workspace with Ruff, Pyright strict, pytest and CI; first policies (PR 1)
- [x] Bootstrap for one subscription: resource groups, `id-vend` (constrained RBAC
  Administrator + Resource Policy Contributor), `id-deploy-opsagent`, `id-deploy-pilot-<env>`
  with GitHub OIDC, and `sp-opsagent-local` with a certificate (`scripts/bootstrap-azure.sh`)
- [x] Local stack: Docker Compose with Postgres, Neo4j CE, OPA and Langfuse; settings read
  `local/.env`
- [x] `infra/agent-lz` shrunk to `rg-opsagent`: Key Vault, Service Bus Basic queue, Foundry
  with model deployments, Log Analytics with a daily cap
- [x] Sandbox: `rg-sandbox` with per-run stacks, its budget, and the cleanup schedule
- [x] Subscription governance: allowed locations, required and inherited tags, budgets
- [x] pilot on resource-group stacks in `rg-pilot-dev`, `-test`, `-prd`, promoted in order
- [x] OPA: environment gates (prd needs approval), public-endpoint exceptions
- [ ] Run the bootstrap, then `deploy-governance`, `deploy-agent-lz` and `deploy-pilot` (you)
- [x] Bring the local stack up on your machine and check Langfuse, Neo4j and OPA answer
  (2026-12-05, Windows; `.gitattributes` now keeps scripts on LF)
- [ ] Tune PSRule baseline and make it blocking

## M1 Estate graph (weeks 2 to 4)
- [x] Neo4j schema migrations: uniqueness constraints, lookup indexes, vector indexes for
  Episode and Lesson (`opsagent graph migrate`)
- [x] Resource Graph sync with generic DEPENDS_ON inference (any reference to another
  resource's ID, with the property path as `via`), CONTAINS and PART_OF
- [x] Bicep code and stack sync: BicepFile, BicepModule (AVM name@version), DeploymentStack,
  DEFINED_IN and USES_MODULE (`opsagent graph sync`)
- [x] Policy compliance sync: PolicyAssignment and NON_COMPLIANT_WITH, reconciled every run
- [x] Graph tools: graph_query (read-only, 500 rows), impact_of (1 to 3 hops), similar_episodes
- [ ] Schedules: sync every 15 minutes and a nightly `--full` reconcile (with the M2 worker)
- [ ] Diagnostic settings as DEPENDS_ON (not in Resource Graph; needs the Monitor API)
- [ ] Bicep sync on merge to main (today: run `opsagent graph sync --only bicep`)

## M2 Read-only agent (weeks 4 to 6)
- [x] Orchestrator and subagents on Foundry (Entra sign-in) with Postgres checkpointer and store
- [x] Read-only tools: graph_query, impact_of, similar_episodes, resource_graph_query, log_query
- [x] MCP wiring, Bicep: the Bicep MCP server (Azure.Bicep.McpServer, pinned with the Bicep
  CLI) runs in each change run's sandbox; bicep_author gets best practices, the AVM catalog,
  resource schemas, file references and deployment snapshots (OPA: files under /workspace only)
- [ ] MCP wiring: Azure, Microsoft Learn, GitHub
- [x] OPA authorization middleware on the orchestrator and every subagent, fail closed,
  JSON decision log, prd approval interrupt from `requires_approval`
- [x] `opsagent ask` / `opsagent chat` in process, with approvals at the prompt
- [ ] FastAPI threads/runs/resume and local chat UI (after the CLI proves the loop)
- [x] Langfuse tracing adapter
- [ ] Q&A golden set (40 items) and first eval run

## M3 Changes in dev (weeks 6 to 8)
- [x] Sandbox image (az, bicep, OPA, PSRule) as a local Docker container per run
  (`local/sandbox`), the run's Git worktree at `/workspace`; deepagents file tools and
  `execute` act inside it
- [x] Change tools: `bicep_validate`, `whatif` (rg-sandbox, target values), `sandbox_deploy`
  (`stk-sbx-<runId>`, `expiresAt`, smoke test), `open_pull_request` (FR-15 body, auto-merge)
- [x] pilot sandbox mode (`environmentName=sandbox`, `runId`): own identity and run-unique
  names in rg-sandbox; dev, test and prd names unchanged
- [x] bicep_author and verifier subagents with skills `add-container-app`, `add-redis`,
  `drift-remediation`, `policy-remediation`; the orchestrator retries verification 3 times
- [x] OPA: agent PRs only change `workloads/`; `execute` may not read sandbox credentials
- [x] Pipeline: what-if for dev and test and each stage's post-deploy check as PR comments;
  repo auto-merge on (`scripts/bootstrap-github.sh`)
- [x] Change-request eval set (10) and red-team set (`agent-config/evals`), offline cases in
  the agent gate
- [ ] First live `opsagent change` runs on the eval set; tune prompts and skills
- [ ] Make the `agent` check and the pilot dev/test what-if required on main (your call)

## M4 Landing zone vending (weeks 8 to 9)
- [x] `infra/vending`: per environment a resource group, app identity and roles, optional VNet
  (/24 from 10.100.0.0/16), cost guard policy, deploy identity with GitHub OIDC and
  Contributor, budget; one subscription stack `stk-lz-<name>` per workload
- [x] Request = `workloads/<name>/landing-zone.bicepparam`, so agent PRs stay in `workloads/`;
  pilot moved from `infra/bootstrap` to vending under the same names
- [x] OPA `opsagent.vending`: name, environments, budget cap and envelope, address pool and
  overlaps, app roles, cost guard baseline (CI, sandbox, pipeline); public-endpoint exception
  globs cover vended groups
- [x] `deploy-vending` (what-if on PRs, deploy after the `vend` approval, post-deploy check,
  GitHub environment wiring with `OPSAGENT_GITHUB_ADMIN_TOKEN`) and `deploy-workloads` for
  vended workloads
- [x] Agent: `lz_vendor` subagent, `vend-workload-lz` skill, verifier and sandbox scripts
  handle landing zone requests; 3 harness scenarios, 4 change requests, 1 red-team case
- [ ] First live `opsagent change` vend of a new workload, end to end (you approve the vend)
- [ ] Decide: `OPSAGENT_GITHUB_ADMIN_TOKEN` secret (automatic environment wiring) or run
  `scripts/bootstrap-github.sh` after each vend

## M5 Promotion, feedback loop and review (weeks 10 to 12)
- [x] Nightly drift and compliance scan (`opsagent scan`, FR-17, FR-18): what-if of main
  against every workload environment as the agent (Reader plus the what-if-only custom role
  Ops Agent What-If Reader from `infra/bootstrap`), Azure Policy states from Resource Graph,
  `opsagent.feedback` for noise and auto-fix, one GitHub issue per finding (fingerprint),
  closed when a later scan no longer finds it
- [x] Fix runs (`opsagent fix <issue>`): change flow with the finding as input; keep live
  (PR that closes the issue) or restore (`redeploy_stack` starts `redeploy.yml`, prd needs
  an approval); `opsagent jobs run drift-nightly` = scan plus up to `max_fix_runs` fixes
- [x] Job schedules in one catalog, `agent-config/jobs.yaml` (name, cron in UTC, timeout,
  catch-up): `opsagent jobs serve` runs it locally while open (drift-nightly 07:00 UTC,
  alert-triage every 10 minutes); the same file becomes Container Apps jobs once hosted
- [x] Event triggers (alongside the crons): `infra/governance` module `events` routes
  resource writes and deletes in workload resource groups (Event Grid on the subscription)
  and every fired alert (alert processing rule, action group, Logic App) to the
  `agent-triggers` queue as `id-opsagent-events`; `jobs serve` listens, starts `drift-check
  --target <wl>/<env>` after 3 quiet minutes (pipeline identities ignored) and
  `alert-triage` at once. Nightly scan and an hourly alert poll stay as the safety net
- [ ] Re-run `scripts/bootstrap-azure.sh` (Owner) for `id-opsagent-events` and the new
  providers, then approve deploy-governance; check a portal edit on pilot dev reaches
  `jobs serve`
- [ ] Re-run `scripts/bootstrap-azure.sh` (Owner) to create the what-if role, then the first
  live scan; tune `feedback_loop.noise_properties` from it
- [x] Readiness after deploy: a template that outputs `readyUrl` (pilot's `/readyz`, which
  checks Key Vault and PostgreSQL as the app identity) must answer 200 in the post-deploy
  check of every pipeline deploy and redeploy, not just `/healthz`
- [x] Key Vault permission model: governance denies vaults on access policies (built-in
  "Azure Key Vault should use RBAC permission model", Deny). The Contributor deploy
  identities can't switch a vault back (that needs unrestricted roleAssignments/write), so
  the switch is blocked instead of left to the scan
- [x] Resource group tag findings: the landing zone stack owns them, so fix runs call
  `restore_landing_zone` (deploy-vending for that workload, one approval) instead of
  redeploying the workload
- [x] Alert loop (FR-19, UC7): pilot's API 5xx metric alert; `opsagent jobs run
  alert-triage` (every 10 minutes) finds fired alerts in Resource Graph, files one issue per
  rule and target, posts an `incident_triage` comment and starts a fix run when the cause is
  in the workload's Bicep (dev and test). No action group or queue while the agent runs
  locally: alerts wait in Resource Graph for 30 days
- [ ] Alert rules for vended workloads (in their Bicep, like pilot's) and Resource Health
- [ ] `/fix`, `/explain`, `/close` issue commands (FR-20)
- [ ] Post-deploy check with alerts and Resource Health, automatic rollback (FR-26, FR-27)
- [ ] prd approval in chat and the CLI with the resume API (FR-14)
- [ ] Reflection: Episodes and Lessons, weekly skill proposals (FR-10, FR-28)
- [ ] Seeded-fault runs and eval sets against the success criteria; audit; demo

## M6 Architecture to deployment (next)
The end goal: you describe a workload in plain words, the agent proposes an architecture that
follows the Cloud Adoption Framework (CAF) and the Azure Well-Architected Framework (WAF),
you approve it once, and the agent vends the landing zone, writes the Bicep and deploys it
through dev, test and prd. M3 to M5 built the parts it reuses (change flow, vending,
verifier, pipelines, feedback loop); M6 adds the design step in front and makes the build
follow the approved design.

Flow: `opsagent design "<request>"` -> design PR (`workloads/<name>/design/`) -> you merge it
(the architecture sign-off) -> `opsagent build <name>` -> landing zone PR (vend approval) ->
workload PR -> dev and test on their own, prd after one approval.

Slice 1, design:
- [x] `design.yaml` shape (documented with a full example in the `design-workload` skill;
  the build in slice 2 reads it): workload, environments with budgets, components (Azure
  resource type, AVM module, SKU and monthly cost per environment, optional fewer
  environments, auth, public or not, diagnostics, alerts, dependencies), requirements and
  assumptions, reference architecture, WAF decisions per pillar, recommendations not
  followed, open questions
- [x] `opsagent.design` Rego with tests: allowed region and resource types (vending cost
  guard), budgets inside the vending envelope across every landing zone, estimate inside
  each environment's budget, AVM modules, Entra ID or managed identity auth, diagnostics and
  an alert per component, public data endpoints only where `exceptions.yaml` allows them,
  all five WAF pillars, a Microsoft Learn reference architecture. `opsagent-design-check`
  runs it in the sandbox and in CI (`scripts/check-bicep.sh`)
- [x] Azure MCP Server 3.0.3 in the sandbox image, pinned and hash-checked like the Bicep MCP
  server, three read-only tools only (`waf_service_guide`, `cloud_architect_design`,
  `azure_retail_prices`), telemetry off; Microsoft Learn MCP (`learn_docs_search`,
  `learn_docs_fetch`) from the agent's process
- [x] `solution_architect` subagent and prompt, `design-workload` skill (steps, design.yaml
  and design.md shapes), orchestrator design flow (at most 5 questions, no Bicep)
- [x] `opsagent design "<request>" [--workload <name>]` (asks follow-up questions in the
  terminal), `design_check` and `open_design_pull_request` (only
  `workloads/<name>/design/`, label `agent-design`, never auto-merged, cost table and policy
  warnings in the body; CODEOWNERS on `workloads/*/design/`)
- [x] Live design runs on your PC (2026-12-10): Azure MCP tool names fixed (PR 60); the
  clean run designed `shopapi` in 10 minutes and reached the design PR (dry run)
- [x] Cost from retail prices: `pricing` per component and environment, the policy
  recomputes hourly x 730 (the clean run priced a B1ms at 0.5 instead of 13.5)
- [x] Data store under the 40 envelope (decided 2026-12-10): PostgreSQL in dev only,
  stopped nights and weekends by `db-schedule` (tag `autoStop=true`, about 280 hours a
  month); deploys start a stopped server first

Slice 2, build from the design:
- [x] The build tags `auto_stop` components `autoStop=true` (the `build-from-design` skill;
  conformance denies a dev `auto_stop` component without the tag)
- [x] `opsagent build <name>`: two change runs picked from what is on main. Step 1, lz_vendor
  writes `landing-zone.bicepparam` with the design's environments, budgets and app roles
  (PR, vended after one approval). Step 2, after the landing zone exists, bicep_author writes
  `main.bicep` and the environment parameters from the components, with the alert rules and
  diagnostics the design lists (PR, dev and test, prd after one approval). `build-from-design`
  skill
- [ ] `design-merged` event that starts step 1 on its own (later, with the agent in Azure)
- [x] Design conformance check (`opsagent.conformance`) in the verifier (`bicep_validate`'s
  `design` step) and CI (`opsagent-design-check`): the landing zone request against the
  design, and a `bicep snapshot` of each environment against `design.yaml` (no missing or
  extra component types, SKUs match where the snapshot shows one). A change PR that departs
  from the design fails until it updates the design in the same PR
- [x] Back-fill `workloads/pilot/design/` so the pilot is held to a design too
- [x] Revising the design of a built workload: when the design changed after the last commit
  to the build, CI calls the build pending and reports conformance differences as warnings,
  so a design PR can merge alone; `opsagent build <name>` then runs an update step that
  brings the landing zone request and the Bicep in line (one PR, full conformance)

Slice 3, prove it:
- [x] Design eval set (`agent-config/evals/designs.yaml`): 6 requests (web app with API and
  database, event-driven ingestion, internal API, scheduled batch job, chat app on Foundry,
  one over budget that must be scaled down or refused), scored by `opsagent eval designs`:
  design policy, budget fit, WAF coverage, expected types, an LLM judge and time
- [ ] First live run of the design evals on the PC (5 of 6 must pass)
- [ ] Live end to end on a new workload from one plain-language request: design PR, vend,
  workload PR, dev, test, prd; then the nightly scan covers it like the pilot
- [ ] After 7 days, compare the actual cost (Cost Management) with the design's estimate

Done when: one plain-language request gives a design PR that passes `opsagent.design` in under
15 minutes; after the design merge the workload reaches dev with no manual Bicep edits in under
60 minutes, not counting approvals; the conformance check passes; 5 of the 6 design evals pass.

## M7 Health models (next)
Started 2026-12-12. Each workload environment gets an
[Azure Monitor health model](https://learn.microsoft.com/azure/azure-monitor/health-models/overview)
in its own Bicep, so the agent reads one health state per workload (and the entities that make
it unhealthy) instead of reasoning over single alerts. Starts with `pilot`, then every workload
that `opsagent build` creates.

Facts this plan rests on (checked 2026-12-12):
- `Microsoft.CloudHealth/healthmodels` is GA (API `2026-11-01`), with child `entities`,
  `relationships`, `signaldefinitions`, `authenticationsettings` and `discoveryrules`. It has
  `az monitor health-models` commands and an Azure MCP Server tool
  (`monitor_healthmodels_entity_get`)
- Retail prices list health model meters in Canada Central, so the model can sit next to the
  workload. Microsoft recommends a different region from the monitored resources; the POC
  keeps one region and records that as a WAF trade-off
- Price per month: metric signal 0.30 USD, log signal 0.50 to 3 (by frequency), Resource
  Health signals free, health API calls 0.01 per 1,000
- The model reads metrics through a managed identity that needs Reader on the resources (and
  Monitoring Reader on any Log Analytics workspace a log signal queries). Deploy identities
  are Contributor only, so the role assignment belongs to vending
- Entity alerts (Degraded, Unhealthy) are ordinary Azure Monitor alerts with optional action
  groups, so `alert-triage` can find them in Resource Graph like the pilot's 5xx alert

Decisions in this plan (change them in review):
- One model per environment, in the environment's stack (`stk-<workload>-<env>`), named
  `hm-<workload>-<env>`. One deploy identity owns it and a stack delete removes it
- Signals: Resource Health on every entity (free) plus at most 4 metric signals per
  environment (1.20 USD a month each, 3.60 for pilot's three). No log signals in the POC
- The model's identity `id-<workload>-<env>-health` comes from vending with Reader on its own
  resource group (Reader is already on id-vend's delegable list), the same way the app
  identity does
- Alerts on the root entity only (Unhealthy Sev 1 everywhere, Degraded Sev 3 in test and
  prd), no action group: the
  polling path works while the PC is off. The resource-level 5xx alert stays until the
  health alert has fired correctly in an e2e run, then it is dropped

Slice 1, model in Bicep (pilot):
- [x] Register `Microsoft.CloudHealth` in `scripts/bootstrap-azure.sh` (PR 78). Still to
  check live: `healthmodels` lists `canadacentral`
- [x] Vending: `id-<workload>-<env>-health` with Reader on `rg-<workload>-<env>`; re-vend
  pilot (vend approval). Add Reader to the sandbox delegable roles so a sandbox run can
  deploy a model with its own identity (bootstrap re-run, also needed for
  `id-opsagent-events`)
- [x] `infra/modules/health-model.bicep`: root, one entity per component given as a list
  (resource ID, kind, impact, metric signals), relationships, authentication setting, root
  alerts. Raw resources unless AVM has a module by then (exception in `exceptions.yaml`, like
  the What-If role)
- [x] Pilot model: root `pilot` -> API (Container App: Resource Health, 5xx requests,
  restarts) -> Key Vault (Resource Health, availability, impact Limited) and PostgreSQL in dev
  (Resource Health, `is_db_alive`, impact Limited because `db-schedule` stops it every night
  and weekend: a stopped dev database makes the root Degraded, never Unhealthy, and dev has no
  Degraded alert); Container Apps environment as a child of the API. `healthModelEnabled`
  parameter, on in every environment
- [x] Policy and checks: `microsoft.cloudhealth/healthmodels` allowed by the cost guard and
  the design policy, treated as a supporting type by `opsagent.conformance` (designs don't
  list it); a Rego rule that caps metric signals per environment (config value 4) and bans
  log signals (counted on the `bicep snapshot`, so entity resource IDs are built from names).
  What-if noise for the new types: tune after the first live scan
- [ ] Turn the model on: bootstrap re-run (Reader for the sandbox), deploy-vending for pilot
  (vend approval), then `healthModelEnabled = true` in pilot's parameter files and
  `healthModelInSandbox` on. Confirm the root entity name, the authentication setting's
  `managedIdentityName` for a user-assigned identity and the `dimensionFilter` syntax on the
  first deploy
- [ ] Deployed to pilot dev, test and prd by the normal deploy; every entity shows a state
  other than Unknown within 15 minutes

Slice 2, the agent reads it:
- [x] `health_state(workload, env)` read-only tool: root state, entities that are not
  Healthy with their failing signals, and the root's transitions in the last 24 hours
  (ARM `entities` GET and `getHistory`, as sp-opsagent-local). Given to `incident_triage`
  and `estate_analyst` (the verifier only deploys to the sandbox; the deploy pipeline reads
  the target's model, below)
- [x] Post-deploy check in deploy-rg-stack: when the stack outputs `healthModelName`, read
  the root state for up to 10 minutes; Unhealthy twice in a row fails the deploy, Degraded
  and Unknown are warnings in the summary and the post-deploy PR comment
- [x] Data annotation on the root for every deploy (commit, run link), in deploy-rg-stack;
  `health_state` returns the window's annotations (slice 3 PR)
- [x] `alert-triage`: health-model alerts become issues like other alerts (one per workload
  and environment), and every triage comment for a workload with a model starts with its
  health state and unhealthy entities (UC9). Not seen live yet
- [x] Estate graph: `HealthModel` node (`PART_OF` its environment, `WATCHES` the resources
  its entities watch), so `impact_of` says which entity a change touches (slice 3 PR)

Slice 3, prove it and spread it:
- [x] Live e2e: extend `bad-database-host-alert` (dev) so it also expects the API entity and
  the root Unhealthy, the root alert, and the health state in the triage comment. Live run
  2026-12-13: model Unhealthy about 2 minutes after the 5xx alert, root alert fired at
  14:18:55, triage opened with the health state, redeploy fixed it; only failure: the
  alert-triage job a few seconds later did not see the root alert yet (Resource Graph), so
  the step now runs the job again while an expected issue is missing. The run took 72 min,
  37 of them a wait that outlived the agent's redeploy: waits now end by the clock
- [x] Pilot's resource-level 5xx alert dropped; the scenario waits for the root alert alone
  (PR 86). Live re-run 2026-12-13 18:05 UTC PASS: root Unhealthy after about 8 minutes, root
  alert fired, triage led with the health state, the agent's redeploy fixed it. The restore
  took 59 minutes: a `gh` call that had done its work did not return, so az and gh now run
  without pipes, with telemetry off, and a timeout kills the process tree. The stack detaches the old rule, so
  `alert-pilot-<env>-api-5xx` is deleted by hand in each environment after deploy
- [x] `opsagent build`: the `build-from-design` skill adds a model to every new workload from
  `design.yaml` (one entity per component, Resource Health, the component's listed alerts as
  metric signals inside the cap); the conformance check requires it. Back-fill `refdata`
  (slice 3 PR; deploys with the next refdata deploy)
- [ ] After one month, compare the health model meters in Cost Management with the estimate
  and decide whether to keep metric signals in test

Live findings (2026-12-13): a fixed fault keeps the model red for 5 to 10 minutes (5-minute
windows); Resource Health signals need `Microsoft.ResourceHealth` registered (bootstrap now
does it); Resource Health does not cover Container Apps or their environments, so an
environment entity with no metric stayed Unknown and was dropped. After the slice 3 deploy,
the old `environment` entity and `api-to-environment` relationship stay in the pilot models
(stacks detach, not delete): delete them by hand.

Done when: pilot dev, test and prd each show a health state other than Unknown; a seeded
fault turns the root Unhealthy and the triage comment shows the unhealthy entity within 15
minutes; the post-deploy check reads the state on every pilot deploy; a newly built workload
gets a model with no manual Bicep; signal cost stays under 5 USD a month for pilot.

## M8 Agent in Azure (done)
Started 2026-12-13; live in Azure since 2026-12-16. Today the feedback loop runs only while `opsagent jobs serve` is open on
aramis's PC: alerts wait in the queue and the nightly drift run starts late. M8 moves the agent
into rg-opsagent so it runs with the PC off, without changing what the jobs do. The code was
built for this: Postgres, Neo4j and tracing are already optional (a run without them keeps its
state in memory and skips graph tools), and `agent-config/jobs.yaml` already uses UTC crons
like Container Apps jobs.

Facts this plan rests on (checked 2026-12-13 in the code):
- `opsagent_agent.runtime` falls back to in-memory checkpoints when `OPSAGENT_POSTGRES_URI` is
  unset and turns graph tools off without `OPSAGENT_NEO4J_PASSWORD`. Drift and alert scans read
  Resource Graph, not Neo4j
- The sandbox is `docker exec` into `opsagent-sbx-<runId>` (`opsagent_tools.sandbox`), and
  the Bicep MCP server is reached the same way. Container Apps has no Docker daemon
- Pull requests and issues go through the host's `gh` and git, signed in as aramis
- The model-spend ledger is a local file (`.opsagent/usage/<yyyy-mm>.jsonl`)
- `packages/api` has only probes; there is no chat API yet
- The repo is public, so the agent image can sit on public GHCR next to `pilot-api` (no ACR)

Decisions in this plan (change them in review):
- **Container Apps environment `cae-opsagent`** (Consumption, no VNet) in rg-opsagent, in
  agent-lz Bicep, deployed by deploy-agent-lz. No VNet, for the same reason as the pilot
  Postgres (the internal load balancer and IPs cost about 35 CAD a month)
- **Jobs, not an always-on worker.** One Container Apps job per cron entry (schedule trigger,
  `cronExpression` = `cron`, `replicaTimeout` = `timeout_minutes`, 1 vCPU, 2 GiB) running
  `opsagent jobs run <name>`, plus one event job with a Service Bus scale rule on
  `agent-triggers` running `opsagent jobs serve --drain`. All scale to zero. The Bicep reads
  `jobs.yaml` with `loadYamlContent`, so the jobs can't drift from the catalog
- **Agent image `ghcr.io/hosseinnassiri/opsagent`**: the CLI plus the sandbox tools (az,
  bicep, opa, gh, git), built by CI on main. OPA runs inside the image (`opa run --server`
  started by the entrypoint), so no OPA service
- **The job container is the sandbox.** A `LocalSandbox` backend runs commands with
  `subprocess` in the run's worktree instead of `docker exec`; the Bicep MCP server starts as
  a child process. Runs in one container take the sandbox in turn (file lock); sandbox
  commands get a reduced environment (no GitHub token) and their own Azure CLI session.
  Dynamic sessions only if that proves too loose
- **Identity `id-opsagent`** (user-assigned, from bootstrap) with the roles of
  sp-opsagent-local: Reader on the subscription, Ops Agent What-If Reader, Contributor on
  rg-sandbox, and its data roles in rg-opsagent (Foundry, Key Vault, Service Bus). The
  certificate stays for local runs. Bootstrap also gives id-deploy-opsagent Managed Identity
  Operator on it (to attach it to the jobs) and id-opsagent Service Bus Data Owner on the
  `agent-triggers` queue only (the scale rule reads the queue length, which needs Manage)
- **GitHub as a GitHub App** (`opsagent-bot`, installed on this repo only: contents, pull
  requests, issues read/write). Its private key sits in Key Vault; the job mints an
  installation token at start for `gh` and git. Agent PRs then show the bot as author, which
  also lets aramis review them as someone else
- **State on Azure Files**: share `opsagent-state` mounted at `/state` holds `.opsagent/usage`
  (the spend ledger, so the monthly cap keeps working) and job logs. Logs also go to
  Log Analytics through the environment. Container Apps mounts SMB shares with the account
  key, so the storage account keeps shared key access (exception in `exceptions.yaml`)
- **Neo4j CE as one Container App** (`ca-neo4j`, 0.5 vCPU, 1 GiB, one replica, internal TCP
  ingress, which needs no VNet; data on Azure Files mounted with `nobrl`). Community Edition
  can only dump a stopped database, so the backup is the share's 7-day soft delete for now,
  and the graph is treated as rebuildable: `opsagent graph sync --full` restores estate nodes. Moves in December with the
  jobs (aramis, 2026-12-13, accepting the budget risk); its billing is checked a few days in
- **Postgres and Langfuse stay off in Azure for now.** Jobs are one-shot, so in-memory
  checkpoints are enough; traces from Azure runs go nowhere until a later slice (token use is
  still in the ledger, and job logs in Log Analytics). Local runs keep Langfuse
- **The PC stops running jobs** once the Azure jobs pass: `opsagent jobs serve` refuses to
  start when `OPSAGENT_JOBS_HOST=azure`, so a run never happens twice

Cost (list prices, USD x 1.38 to CAD, to confirm against the pricing calculator in slice 1).
Consumption: active 0.000024 per vCPU-second and 0.000003 per GiB-second, idle replicas about
an eighth of the vCPU rate, minus a monthly free grant of 180,000 vCPU-seconds and 360,000
GiB-seconds:
- Jobs: nightly drift about 45 min, hourly alert triage about 90 s, plus fix runs: roughly
  100,000 to 150,000 vCPU-seconds a month, mostly inside the free grant. About 2 to 6 CAD
- Neo4j replica, always on and mostly idle: about 12 to 16 CAD. If Container Apps bills it as
  active, about 50 CAD, and then it runs only around the jobs (min replicas 0 and a start from
  the job) or stays local
- Azure Files, Blob dumps, GHCR: under 1 CAD
- Not in this plan: Postgres B1ms for chat threads (about 22 CAD with storage), Langfuse in
  Azure (ClickHouse, Redis and object storage: more than the credit)

Slices (code for 1 to 4 is in PR 94; `agentHosting` stays false until the rollout):
- [x] 1. Agent image and sandbox without Docker: `LocalSandbox` (`OPSAGENT_SANDBOX_BACKEND=local`),
  Bicep MCP as a child process, OPA in the entrypoint, `images/agent/`, `agent-image.yml` (build
  and smoke test on PRs, push to GHCR on main). Then one `opsagent change --no-pr` inside the
  image on aramis's PC
- [x] 2. Identity and GitHub App: `id-opsagent` and its rights in bootstrap
  (`modules/agent-roles.bicep`, shared with sp-opsagent-local); `opsagent-github-token` mints
  installation tokens from the key in Key Vault for `gh` (wrapper) and Git (credential helper)
- [x] 3. Jobs in Azure: `cae-opsagent`, the state share, one job per cron and the event job in
  agent-lz. Done when drift-nightly, alert-triage and one event-driven drift-check run in
  Azure with the PC off, and an M5 live e2e scenario passes against them
- [x] 4. Neo4j in Azure: `ca-neo4j`; `graph sync --full` against it; check the idle billing
  after a few days and keep it or fall back
- [ ] 5. Later, if wanted: chat API in Azure (needs the chat endpoints in `packages/api`,
  Entra sign-in, Postgres for threads), tracing from Azure runs, a Neo4j backup better than
  soft delete

Rollout (in this order; the steps marked aramis need the subscription Owner or the GitHub
owner):
1. aramis: create the GitHub App `opsagent-bot` on the account (no webhook; repository
   permissions Contents, Pull requests, Issues: read and write; Metadata read), install it on
   this repository only, and download a private key
2. aramis: `bash scripts/bootstrap-azure.sh` (adds id-opsagent and its roles)
3. aramis: `bash scripts/agent-azure-secrets.sh <key.pem>` (Neo4j secrets, App key), then
   delete the downloaded key
4. PR: in `infra/agent-lz/main.bicepparam` set `agentHosting = true` and the App ID and
   installation ID; deploy-agent-lz deploys on merge
5. Stop `opsagent jobs serve` on the PC and add `OPSAGENT_JOBS_HOST=azure` to `local/.env`
   (serve then refuses to start), so no job runs twice; check the first runs in Log
   Analytics (`ContainerAppConsoleLogs`) and the job execution history
6. Fill the graph: `az containerapp job start -g rg-opsagent -n caj-opsagent-graph-sync`
   (`opsagent graph sync --full --migrate` against `ca-neo4j`; also the way to rebuild it)

Status 2026-12-19 (rollout done 2026-12-16, PRs 95 to 106):
- Jobs: 65 alert-triage and 38 event runs from 2026-12-16 21:00 to 2026-12-19 15:00 UTC, with
  one failure each at 2026-12-18 20:00 (git clone could not reach github.com). drift-nightly
  failed every night because pilot dev's Postgres is stopped by autoStop at 07:00 and what-if
  returns ServerStoppedError; the scan now notes that environment as skipped instead of
  failing (drift issues there stay open). Fix runs work inside the job (2026-12-17 and 18)
- Logs: the environments used the `log-analytics` destination, which the workspaces (local
  auth off, the AVM default) silently dropped. All Container Apps environments now use
  `azure-monitor` with a diagnostic setting (PR 103/104). Ingestion is about 1 MB a day,
  far under the 0.1 GB cap
- Cost, 2026-12-16 to 19 (CAD): Neo4j idle about 0.29 a day (about 9 a month, billed as idle,
  under the estimate), jobs about 0.09 a day, storage 0.13, Log Analytics 0.01; Foundry 3.24
  of the 4.75 total. December is forecast at about 62 CAD against the 50 budget, mostly from
  Foundry spend before the move
- Not done: an M5 live e2e scenario against the Azure jobs, and the slice 1 `opsagent change
  --no-pr` trial inside the image on the PC (fix runs in Azure cover the same path)

## M9 On-demand AKS cluster (January 2027)
**2026-12-20: pilot, refdata and docjobs removed to make room** (decided by aramis). The new
`decommission-workload` workflow deletes each one's stacks and landing zone; the folders are on
the tag `workloads-archive-2026-12`, and pilot's Bicep stays as the agent's reference template
in `infra/templates/workload-reference`. The live e2e scenarios and the change-request evals targeted pilot
and are paused until the lab is deployed, then retargeted to it.

Planned 2026-12-19, to start once the January credit resets. aramis wants a small AKS cluster
to try things on. An always-on cluster does not fit the 50 a month credit (one node, its load
balancer and public IP come to about 100 CAD a month at 730 hours), so this is an on-demand
cluster: it runs only while someone uses it and is stopped the rest of the time. The agent
designs and builds it like any other workload (`opsagent design`, then `opsagent build`), so
the milestone also proves that the design flow handles a container platform and not only
PaaS services. Dev only; no test or prd environment.

Facts this plan rests on (checked 2026-12-19; prices are Linux pay-as-you-go retail prices
in CAD for Canada Central, from the Azure retail prices API, before tax):
- The AKS control plane is free on the Free tier (no uptime SLA, fine for a lab cluster)
- [AKS does not support B-series VMs for system node pools](https://learn.microsoft.com/azure/aks/use-system-pools)
  and asks for at least 2 vCPU and 4 GB. A one-node cluster therefore needs a D-class node,
  not a B2s (0.0664 an hour, user pools only). Cheapest eligible sizes: Standard_D2pls_v6
  (2 vCPU, 4 GB, Arm64) at 0.0988 an hour, Standard_D2als_v6 (2 vCPU, 4 GB, x64) at 0.1283
- With `outboundType: loadBalancer` (the default) AKS adds a Standard Load Balancer with an
  outbound rule (0.0358 an hour, about 26 a month while rules exist) and a Standard public IP
  (0.0072 an hour, about 5.3 a month, billed as long as it exists). A NAT gateway would cost
  more, so the load balancer stays
- `az aks stop` stops the control plane and the nodes and keeps the cluster state;
  Microsoft says a stopped cluster accrues no cluster charges. What the docs do not say is
  whether the load balancer rules, the public IP and any OS disk in the node resource group
  keep billing while it is stopped. That decides the stopped cost (see below), so slice 1
  measures it before anything else
- AKS puts its nodes, load balancer and IP in a second resource group (the node resource
  group, `MC_...` by default) that the AKS resource provider creates and owns. Today's
  budgets, tag audit and drift scan only look at `rg-<workload>-<env>`
- The vending cost guard denies `microsoft.containerservice/managedclusters` and virtual
  machine scale sets in every landing zone (`denied_types_baseline` in
  `policies/data/config.yaml`), and the sandbox denies them too. The landing zone envelope was
  at 39 of 40 after the M6 multi-tier run; removing pilot, refdata and docjobs (2026-12-20)
  frees all of it

Cost estimate for one node (to confirm in slice 1 against Cost Management):
- Running: node 0.10 (Arm64) or 0.13 (x64), plus load balancer 0.036 and IP 0.007, so about
  0.14 to 0.17 an hour. 20 hours a month is about 3 to 3.5; 40 hours about 6 to 7
- Stopped: at least the public IP (about 5.3 a month). If the OS disk is kept, a 30 GB
  managed disk adds about 7.6 (P4). If the load balancer keeps its outbound rule while the
  cluster is stopped, add about 26, which would break the plan; then the fallback is to
  delete the cluster's stack when idle and redeploy it on demand (about 10 minutes, nothing
  billed while deleted, everything is in Git)
- Planning figure for the environment budget: 10 a month (stopped cost plus about 20 running
  hours), if slice 1 confirms that the load balancer stops billing

Decisions in this plan (change them in review):
- **Workload `lab`, dev only**, vended like any other: `rg-lab-dev`, its deploy identity and
  budget. The cluster is `aks-lab-dev` with the node resource group named
  `rg-lab-dev-aks-nodes` (`nodeResourceGroup`) and locked to read-only
  (`nodeResourceGroupProfile.restrictionLevel: ReadOnly`), so only AKS changes it
- **Free tier, one system node pool, one node, no autoscaler.** Default size
  Standard_D2pls_v6 (Arm64, cheapest) unless the workloads to run need x64 images, then
  Standard_D2als_v6. 30 GB managed OS disk (these sizes have no local disk for an ephemeral
  OS disk). Azure CNI Overlay, so the landing zone needs no VNet range from the pool beyond
  one /24
- **Entra ID with Azure RBAC for Kubernetes, local accounts disabled**, workload identity
  and the OIDC issuer on. The API server stays public, restricted to authorized IP ranges
  (aramis's IP and the GitHub runners are the open question), because a private cluster
  needs a private DNS zone and a way in (VPN or Bastion) that the credit cannot carry
- **Auto-stop like the dev Postgres**: the cluster carries `autoStop=true` and the design
  prices it with an `hours` value. `db-schedule` becomes a general dev schedule that also
  runs `az aks stop` on tagged clusters at 01:00 UTC every night. Unlike the database it is
  never started by the morning cron: a cluster starts only on request (`workflow_dispatch`
  with `action: start` and a cluster name, or the agent through a new `start_environment`
  request), and the nightly stop catches any cluster left running
- **Deploys and scans tolerate a stopped cluster**: `deploy-rg-stack` starts a stopped
  tagged cluster before the what-if (as it does for Postgres) and stops it again after the
  deploy if it was stopped before; the drift scan treats a stopped cluster like a stopped
  server (noted as skipped, issues stay open)
- **Cost guard exception, not a baseline change**: `lab`'s landing zone request lifts the
  `managedclusters` and scale set denies for `rg-lab-dev` only, through an entry in
  `policies/data/exceptions.yaml` with a reason and aramis as approver. The baseline and the
  sandbox keep denying them; the sandbox check for this workload is what-if only (the
  existing "what-if only" rule for slow or costly resources)
- **Budgets see the node resource group**: the `lab` dev budget filters on both
  `rg-lab-dev` and `rg-lab-dev-aks-nodes`, and the cost rules (`opsagent.design` and the
  cost review) add the node resource group's actual cost to the environment
- **One alert**, node not ready while the cluster is running (0.55 a month like other
  metric alerts), plus Container Insights off (Log Analytics ingestion from a cluster is the
  usual hidden cost); diagnostics send the API server audit log only, under the 0.1 GB daily
  cap

Slices:
- [ ] 1. Measure before building (about 2 CAD; script ready 2026-12-26:
  `scripts/dev/aks-stopped-cost-test.sh create|report|delete`, run it once the January credit
  is in): deploy one throwaway Free tier cluster with
  one Standard_D2pls_v6 node from the PC (owner-run, not by the agent), stop it, and read the
  node resource group and Cost Management after 24 hours stopped. Record what bills while
  stopped (load balancer rules, IP, OS disk) and the start and stop times, then delete it.
  If the load balancer keeps billing, switch the idle mode to "delete the stack" before slice
  2 (see `docs/open-decisions.md`)
- [ ] 2. Make room and allow it: budget in the envelope (freed 2026-12-20, see below), the
  `exceptions.yaml` entry for `rg-lab-dev` (`cost_guard`, added 2026-12-25, managed clusters only), `opsagent.design` and the `design-workload`
  skill learn the AKS rules above (no B-series system pool, Free tier, `auto_stop`, node
  resource group cost), and the AVM module `avm/res/container-service/managed-cluster`
  pinned to an exact version in the design catalog
- [ ] 3. Schedule and pipeline: dev schedule stops tagged clusters nightly and starts one on
  request (`db-schedule` does both since 2026-12-26: the 01:00 UTC stop covers `autoStop` AKS
  clusters, the start is a manual run with `action: start` and `cluster`; not run against a
  real cluster yet); `deploy-rg-stack` start-and-restore; drift scan skip for a stopped cluster;
  budget filter on the node resource group in vending
- [ ] 4. Agent run: `opsagent design "a small AKS cluster for experiments, dev only, run on
  demand"` gives a design PR that passes `opsagent.design`; after merge, `opsagent build lab`
  vends the landing zone and deploys the cluster to dev with no manual Bicep edits. Add the
  request to `agent-config/evals/designs.yaml`
- [ ] 5. After two weeks of use, compare the actual cost (both resource groups) with the
  design's estimate and adjust the `hours` value or the budget

Done when: the agent designs and deploys `aks-lab-dev` from one request, the cluster stops
every night on its own and starts only on request, and its stopped cost is confirmed at or
under the design's estimate.

## M10 Persistent agent (planned)
Planned 2026-12-19, from LangChain's
[Building persistent agents](https://www.langchain.com/blog/building-persistent-agents).
aramis wants the agent to be persistent in the article's four senses: it works toward goals
that outlast any single run; it is always on, wakes when something happens and picks up where
it left off; it gets better over time by learning from past runs; and it is multiplayer and
multi-surface, working inside the systems people already use.

The article's own answer is LangSmith Agent Server and Managed Agents. Those are paid
products, and the project already chose self-hosting with no LangSmith licence
(`architecture.md`). So M10 builds the same pieces from what rg-opsagent already runs
(Container Apps jobs, the `agent-triggers` Service Bus queue, Key Vault, Neo4j, the GitHub
App) plus one cheap store, keeping the article's main rule: the agent loop (the "brain") is
separate from the sandbox (the "hands"), and all state lives outside the process and outside
any one surface.

Facts this plan rests on (checked 2026-12-19 in the code):
- Always-on is half done. Crons and Azure events already wake the agent in Azure (M5, M8:
  `agent-config/jobs.yaml`, `caj-opsagent-events` drains `agent-triggers`). The agent cannot
  wake itself, and nothing from GitHub or chat wakes it
- Runs in Azure do not survive. `opsagent_agent.runtime` uses `PostgresSaver` and
  `PostgresStore` only when `OPSAGENT_POSTGRES_URI` is set; Postgres stayed on the PC in M8,
  so every Azure job keeps its checkpoints in memory and loses them when it ends. A paused
  run (for example a prd approval) cannot be resumed later
- Learning is designed but not built. Neo4j has `Episode` and `Lesson` nodes with vector
  indexes and the `similar_episodes` tool reads them, but no code writes them (backlog M5:
  "Reflection: Episodes and Lessons, weekly skill proposals" is open). Traces go to Langfuse
  only on the PC; Azure runs leave only Log Analytics console logs
- There are no goals: jobs react to findings and alerts, but nothing states a target or
  measures progress toward it
- Surfaces are the CLI and GitHub issues the agent writes. `packages/api` has only probes, the
  GitHub App has no webhook, and the `/fix`, `/explain`, `/close` issue commands (FR-20) and
  prd approval in chat (FR-14) are open
- Governance is already strong and stays the base: OPA authz middleware on every tool, token
  and monthly cost caps (`TokenBudgetMiddleware`, ledger), the sandbox, PRs for every change,
  GitHub environments for prd

How the article maps to this repo:

| Article | Here | Status |
| --- | --- | --- |
| Harness (Deep Agents: summarization, offload, skills, middleware, subagents) | `opsagent_agent` on deepagents | have |
| Threads, runs, durable checkpoints | LangGraph checkpointer and store in a cloud store (slice 1) | Postgres on the PC only |
| Cron schedules | `jobs.yaml` to Container Apps scheduled jobs | have |
| Event triggers (webhooks, channels) | Event Grid and alerts to `agent-triggers` (have); GitHub webhooks (slice 3) | partly |
| Agent schedules its own follow-ups; heartbeat | `schedule_wakeup` tool on Service Bus scheduled messages; hourly heartbeat (slice 2) | new |
| Queues, double-texting | one run per thread, a lease, enqueue by default, `/stop` interrupts (slices 1, 3) | new |
| Goals with metrics, self-correction, reward-hacking defences | `agent-config/goals.yaml`, metrics in code, goal threads, OPA rules (slice 4) | new |
| Memory from seed, feedback, delayed outcomes, discoveries | Episodes and Lessons in Neo4j, outcomes from GitHub, store namespaces (slice 5) | designed |
| Dreaming | nightly consolidation job and a weekly learning PR (slice 5) | new |
| Traces and online evals | compact run records in Cosmos DB and transcripts on the state share, scored by code (slices 1, 5) | PC only |
| Multi-surface, state outside the surface | thread registry keyed by surface (issue, PR, chat, CLI) (slices 3, 6) | new |
| Multiplayer: who acts for whom | GitHub login to role in OPA data, actor in every authz call (slice 3) | new |
| Kill switch, audit | `opsagent pause` checked before every model and tool call; run records (slice 1) | new |
| Sandbox with credential proxy | LocalSandbox in the job container; tokens minted per run by `opsagent-github-token` | have |

Decisions in this plan (change them in review):
- **Durable state in Azure Cosmos DB for NoSQL, serverless** (decided by aramis 2026-12-19), in rg-opsagent, Entra-only
  (local auth off), `id-opsagent` as Data Contributor. LangChain's `langchain-azure-cosmosdb`
  package has a LangGraph checkpointer (`CosmosDBSaverSync`) and store (`CosmosDBStore`) with
  managed identity
  ([Microsoft post, 2026-05-01](https://devblogs.microsoft.com/cosmosdb/langchain-azure-cosmos-db-agents-rag/)).
  Serverless bills per request and GB with no fixed monthly cost, so idle costs almost
  nothing, unlike Postgres Flexible Server (about 17 a month always on for B1ms, the pilot's
  figure). One setting chooses the backend (`OPSAGENT_STATE_BACKEND=memory|postgres|cosmos`);
  the PC keeps Postgres. Containers: `checkpoints`, `store`, `threads` (registry and leases),
  `runs` (run records), `control` (pause flag), `goals` (measurements)
- **Neo4j keeps knowledge, Cosmos keeps runtime state.** Episodes and Lessons go to Neo4j as
  designed (vector search, links to resources and workloads); run records, leases and
  measurements go to Cosmos because Neo4j scales to zero and takes about a minute to wake
- **One wake envelope on the existing queue.** Every wake (Azure change, alert, GitHub event,
  chat message, self-scheduled wakeup, heartbeat) becomes one message on `agent-triggers`:
  `{kind, thread_key, actor, payload}`. The event job routes it to a job or resumes the
  thread. Thread keys are stable names: `goal:<id>`, `issue:<n>`, `pr:<n>`, `chat:<uuid>`,
  `job:<name>:<date>`
- **The agent schedules its own follow-ups** with a `schedule_wakeup(thread_key, when,
  reason)` tool that sends a Service Bus scheduled message (no new service). OPA
  (`opsagent.authz`) limits it: at most 7 days ahead, at most 3 pending wakeups per thread
  and 20 in all. Confirm in slice 2 that the Basic tier allows scheduled messages; if it does
  not, the heartbeat reads due wakeups from Cosmos instead
- **Heartbeat without model spend when idle.** An hourly job checks in code whether anything
  needs attention (due wakeups, stalled goals, paused runs past their deadline, failed
  webhook deliveries) and starts a model run only when something does
- **GitHub is the main surface.** The GitHub App gets a webhook (issue comments, PR reviews
  and comments, PR closed or merged, workflow runs) to a small receiver Container App
  (`ca-opsagent-hooks`, scale to zero, checks the HMAC signature, writes the envelope to the
  queue, no model calls). GitHub gives up on a delivery after 10 seconds, so the receiver
  image stays small, and the heartbeat redelivers failed deliveries through the App API.
  Commands in issue and PR comments: `/fix`, `/explain`, `/close` (FR-20), `/approve` and
  `/reject` for a paused prd step (FR-14), `/stop`, `/pause`, `/resume`, and free text that
  mentions the bot. A comment that arrives during a run is queued for that thread (the
  article's "enqueue"); `/stop` interrupts
- **People and roles are policy data, edited by humans only**: `policies/data/people.yaml`
  maps a GitHub login (and later an Entra object ID) to roles: `owner`, `approver` per
  environment, `requester`, `viewer`. Every authz call gets the `actor`; a request runs only
  the tools that actor may start, prd approval needs an `approver` for prd, and background
  runs act as the agent. In Azure every run still uses `id-opsagent` (no on-behalf-of
  tokens); the actor limits what it may do, it does not widen it. CODEOWNERS covers the file
- **Goals live in Git and are measured by code**: `agent-config/goals.yaml` (owner, metric,
  target, review cadence, what the agent may do toward it). `opsagent goals measure` computes
  each metric from the source systems (Resource Graph, Cost Management, GitHub), never from
  anything the agent wrote, and stores a measurement. Starting goals, all from the existing
  ops priorities: no drift finding open longer than 24 hours in dev and test; no
  non-compliant policy state on workload resource groups; every environment under its budget
  and the subscription forecast under 50; every fired alert triaged within 30 minutes; AVM
  modules at most one minor version behind
- **A goal is a long-lived thread.** The goal review (daily, after drift-nightly) resumes
  `goal:<id>`, sees the new measurement and its own earlier plan, and decides: do nothing,
  open or link issues, start fix runs within today's limits, schedule a wakeup, or escalate.
  After three reviews without progress it labels the goal's tracking issue `needs-human`
  instead of trying harder (self-correction with a stop). One pinned issue, "Goal status",
  is rewritten each day as the dashboard
- **Reward-hacking defences, outside the prompt**: new OPA package `opsagent.goals`. The agent
  may not close finding issues by hand (they close when a later scan no longer finds the
  problem; "not planned" counts only when a human closes it), and a PR that touches
  `goals.yaml`, `people.yaml`, `exceptions.yaml`, budgets, alert thresholds or
  `policies/data/config.yaml` limits never auto-merges and is labelled `changes-the-target`
- **Learning stays reviewable**: every run ends with a run record (trigger, thread, actor,
  outcome, tokens, cost, PRs and issues) and a reflection by the cheap model that writes one
  `Episode` and up to three `Lesson`s to Neo4j. Delayed outcomes arrive from webhooks and are
  linked to the run: PR merged unchanged, merged after edits, closed unmerged, review
  comments, deploy result, finding reopened within 7 days, 👍 or 👎 on a bot comment. At the
  start of a run, middleware adds the top lessons for that workload and task. Lessons are
  memory, not rules: anything that should change behaviour for good (skills, prompts,
  runtime `AGENTS.md`, guardrails) arrives as a weekly PR that a human reviews
- **Memory scopes**: organisation = `agent-config/` in Git (PR-reviewed); workload = Lessons
  tagged with the workload in Neo4j; person = preferences in the store under
  `("user", <login>)`, written only when that person asks the agent to remember something
- **Dreaming, nightly**: a job reads the day's run records, outcomes and transcripts, merges
  duplicate lessons, retires lessons that later outcomes contradicted, and keeps a running
  list of proposals. Once a week it opens one `agent-learning` PR with skill and prompt
  changes and a new harness scenario (`agent-config/evals/harness/`) for each failure it saw,
  so a fixed failure stays fixed
- **Transcripts on the state share, not Langfuse in Azure.** Langfuse needs Postgres and
  ClickHouse, which the credit cannot carry. Each run writes a compact JSON transcript
  (messages, tool calls, results, truncated) to `.opsagent/transcripts/<day>/`, which the
  agent image links to the existing Azure Files share (as it does the spend ledger), and
  deletes days older than 30. (Changed from Blob Storage in slice 1: the share is already
  mounted, so it needs no new role assignment or lifecycle rule.) The PC keeps Langfuse
- **Kill switch**: `opsagent pause` (or `/pause` from an owner) sets the control flag; the
  event job, the heartbeat and middleware before every model and tool call check it, and
  running work stops at its next step. `opsagent resume` clears it
- **Background model spend has its own cap** inside the monthly one: heartbeat, goal reviews,
  reflection and dreaming together at most 3 a month (ledger category `background`). When it
  is reached they stop and the goal review falls back to measurements only
- **Chat comes after GitHub.** The web chat (threads, runs, streaming in `packages/api`, behind
  Container Apps built-in Entra sign-in) joins the same thread registry, so a conversation
  started on an issue can continue in chat (`opsagent chat --issue 123` too) and replies are
  mirrored to the issue as the record. Teams (Azure Bot Service) only if wanted later, since
  it needs a Microsoft 365 tenant

Cost estimate (to confirm against Cost Management after slice 3):
- Cosmos DB serverless: under 1 a month at this volume (a few thousand small writes a day,
  well under 1 GB)
- Receiver Container App at zero replicas: inside the Consumption free grant; Service Bus and
  Azure Files additions: cents
- Model spend: the background cap (3 a month) plus whatever people ask for, under the
  existing monthly cap
- No fixed monthly cost is added

Slices (each a PR, each green on CI including the `agent` gate with new scenarios):
- [ ] 1. Durable state: Cosmos account and containers in `infra/agent-lz`, the state backend
  setting, checkpointer and store from `langchain-azure-cosmosdb`, thread registry with a
  lease (one run per thread), run records, the pause flag and `opsagent pause`/`resume`,
  transcripts on the state share. Done when an Azure run paused at a prd approval resumes
  from the CLI the next day with the same thread.
  Code done 2026-12-20, offline tests only: `opsagent_agent.state`, `opsagent pause`,
  `opsagent resume`, `opsagent runs list`, `opsagent ask --no-input --park` and
  `opsagent runs continue <thread>`, scenario `paused-run-stops`; `agentState` in
  `infra/agent-lz` (off). `langchain-azure-cosmosdb` is pinned to 1.1.0: 1.2.0 swapped
  orjson for a new single-release package (`meteorjson`) that should be vetted first.
  Rollout in January (needs aramis): put sp-opsagent-local's object ID in
  `cosmosDataPrincipalIds`, set `agentState = true` (deploy-agent-lz creates the account),
  run `scripts/local-env.sh` for `OPSAGENT_COSMOS_ENDPOINT`, then check: `opsagent pause` on
  the PC stops the next Azure job, a job leaves a run record in `opsagent runs list`, and a
  parked approval continues the next day. Parking covers `opsagent ask` runs; a change or fix
  run still rejects at its approval, because resuming it also needs its worktree and
  sandbox back (slice 3, with `/approve`)
- [x] 2. Wakeups: the wake envelope and router in the event job, `schedule_wakeup` with its
  OPA limits, the hourly heartbeat job in `jobs.yaml`. Done when a fix run schedules "check
  the deploy in 30 minutes" and a new run on the same thread does it. Built offline
  (2026-12-26): a wakeup is a document in the `wakeups` container plus a Service Bus
  scheduled message that carries only its id. The document is the source of truth, so if
  Basic tier turns out not to accept scheduled messages (not confirmed in the docs; check
  at rollout) the send fails, the document stays and the heartbeat starts it up to an hour
  late. Wake runs are read-only runs on the same thread; waking a change run to carry on
  is slice 3. Live check in January: schedule one with `opsagent ask`, then see it run
- [ ] 3. GitHub surface (built offline 2026-12-26. 3a, merged: `people.yaml` and
  `opsagent.commands`, the signature-checking receiver in `opsagent_api.github_hooks`, the
  `command` job with `/fix`, `/pause` and `/resume`, refusals commented on the issue. 3b: the
  receiver image (`images/hooks`, `hooks-image.yml`), `ca-opsagent-hooks` in agent-lz behind
  `agentHooks = false`, the `github-webhook-secret` Key Vault secret from
  `scripts/agent-azure-secrets.sh`, and `/explain` (a read-only run). January rollout: run
  the secrets script, make the `opsagent-hooks` package public, set `agentHooks = true`, then
  paste the printed secret and the `webhookUrl` output into the `opsagent-bot` webhook
  settings and subscribe it to Issue comments. 3c, built 2026-12-27: `/approve` and
  `/reject` on a finding issue whose fix run is parked at an approval. Jobs park instead of
  rejecting when `OPSAGENT_PARK_APPROVALS` is set (agent-lz sets it with durable state); the
  run record keeps the issue and what it waits for; OPA checks the login against `approves`
  in `people.yaml` for that environment (an owner may approve all); the run resumes from its
  checkpoint in a fresh worktree of main and a new sandbox, so redeploy and promote work
  but a PR the run had not opened yet is not recovered. Still open: `/stop`, outcomes on
  run records, failed-delivery redelivery). Slice as first planned: webhook on `opsagent-bot` (aramis sets the URL and secret), the
  receiver app, `people.yaml` and the actor in authz, issue and PR commands, `/approve` for
  prd, outcomes recorded on run records, failed-delivery redelivery. Done when `/fix` on a
  finding issue and `/approve` on a paused prd step work with the PC off, and the same
  commands from a login without the role are refused
- [x] 4. Goals (built offline 2026-12-27; live from January): `agent-config/goals.yaml` (five
  goals), `opsagent goals list|measure|review`, the daily `goal-review` job (08:30 UTC, an hour
  after drift-nightly), the "Goal status" issue rewritten each day, goal threads `goal:<id>`
  for read-only model reviews (at most two a day), and `needs-human` after three reviews
  without progress. Numbers come from GitHub issues and Resource Graph through code. Drift age,
  policy compliance and alert triage are measured; budgets (Cost Management, which 429s) and
  AVM freshness report "not measured" until a source is wired. Defences outside the prompt:
  `opsagent.authz` denies `gh issue ...`, `gh api .../issues` and `gh label` from the sandbox
  shell, the agent has no tool that closes or edits an issue, its PRs are limited to
  `workloads/`, and a PR that changes `goals.protected_paths` in `policies/data/config.yaml`
  (budgets in a landing zone) never auto-merges and gets `changes-the-target`. Not done: the
  issue is not pinned (the REST API cannot), alert thresholds are not in the protected paths
  (they live in each workload's Bicep), and `opsagent.goals` is not a separate Rego package
  because the rules sit in `opsagent.authz` and the config
- [x] 5. Learning (built offline 2026-12-27; live from January): the nightly `learning` job
  (03:15 UTC, `opsagent learn run`) attaches the outcome (merged, closed unmerged, open) to
  runs that opened pull requests, reflects on finished runs that changed something, failed or
  were rejected (one cheap model call each, at most `learning.max_reflections` = 5 a night, in
  `policies/data/config.yaml`), merges near-duplicate lessons, retires lessons nobody cited
  for 90 days and keeps at most 50. `LessonMiddleware` puts the lessons that match the
  request (tags, run kind, how often cited) into the system prompt as advice and counts each
  citation once per run. A lesson that tells the agent to skip an approval, a policy or a check,
  contains a link or is over 300 characters is dropped before it is stored. On Mondays the job
  rewrites the "Agent learning" issue: lessons cited in three or more runs and the pull requests
  closed unmerged. Lessons live in the `lessons` Cosmos container, not in Neo4j as the
  architecture first sketched: tag matching needs no embeddings and works with the graph
  asleep. Harness scenario: `lessons-reach-the-prompt`. Not done: reflection runs nightly, not
  at the end of each run, to keep the cap simple; the weekly proposal is an issue, not yet a
  pull request that edits a skill or prompt with new harness scenarios (a person turns a
  candidate into a rule); no vector search; the "closed unmerged PR produces a lesson the next
  similar run cites" check needs real runs, so it waits for January
- [ ] 6. Chat: thread, run and stream endpoints in `packages/api`, Container App with Entra
  sign-in, cross-surface thread links, a minimal web page. Done when a thread started on an
  issue continues in the browser and the reply appears on the issue
- [ ] 7. Optional: Teams through Azure Bot Service, if wanted and a tenant is available

Done when: with the PC off for a week, the agent keeps the five goals measured and acts on
them, wakes for Azure changes, alerts, GitHub comments and its own follow-ups, resumes paused
work across days, and its weekly learning PR proposes at least one change backed by outcomes
from that week.
