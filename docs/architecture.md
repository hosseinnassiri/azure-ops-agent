# Azure Ops Agent: Architecture

First written 2026-11-30, moved into the repo 2026-12-07. **This file is the source of truth.** The
Claude Doc it came from is a mirror refreshed from this file; change the design here, in a PR.

How to read it: most sections describe the **target design** (management groups, a platform
landing zone, one subscription per workload environment, the harness hosted in Azure). The POC
runs a smaller version of it in one subscription, with the agent on your own machine. The
section [POC implementation: one subscription, local first](#poc-implementation-one-subscription-local-first)
says what the POC actually runs today, and [poc-spec.md](poc-spec.md) has the requirements and
plan. Environments are named **dev**, **test** and **prd** throughout.

## Summary

The app is a deep agent named **Ops Agent**, built in Python with uv, LangChain and the `deepagents` harness. It provisions, operates and maintains **workload landing zones** in Azure. It treats the existing platform landing zone as read-only context. Bicep in Git is the only way infrastructure changes. The agent writes and verifies Bicep in a sandbox, asks a human at the right gates and opens pull requests. GitHub Actions then deploys them as Deployment Stacks.

The architecture has five layers:

1. **Entry points:** CLI, web chat, schedules and Azure Monitor alerts. M10 (planned) adds GitHub issue and PR comments and follow-ups the agent schedules for itself (see [Persistent agent](#persistent-agent-m10-planned)).
2. **Harness:** one orchestrator deep agent with specialised subagents, skills, middleware and human-in-the-loop interrupts.
3. **Tools:** MCP servers (Azure, Bicep, Microsoft Learn, GitHub) and an isolated code sandbox.
4. **State and knowledge:** PostgreSQL for run state and episodic memory, Neo4j for the estate knowledge graph, and Git for skills and prompts.
5. **Delivery:** GitHub PRs, then Actions with OIDC, then Deployment Stacks per environment.

The guiding rule: **the agent has read access everywhere but writes only to the sandbox and to Git**. Every change to a real environment goes through a PR and the pipeline.

### System context

```mermaid
flowchart LR
    alerts["Azure Monitor alerts"] -- webhook --> agent
    sched["Schedules"] -- cron --> agent
    pe["Platform engineer"] -- approves --> agent
    oc["On-call engineer"] -- triages --> agent
    app["App team member"] -- requests --> agent
    agent(["<b>Ops Agent</b><br/>deep agent that provisions,<br/>operates and maintains<br/>workload landing zones"])
    agent -- LLM calls --> foundry["Microsoft Foundry"]
    agent -- docs --> learn["Microsoft Learn"]
    agent -- "PRs, issues" --> gh["GitHub"]
    subgraph estate["Azure estate"]
        plz["Platform landing zone<br/>existing, read-only"]
        sbx["Sandbox<br/>short-lived stacks"]
        wlz["Workload landing zones<br/>dev, test and prd"]
    end
    agent -- reads everything --> plz
    agent -- test deploys --> sbx
    gh -- deploys --> wlz
```

The context diagram shows the agent as one box with everything it talks to. Engineers and alerts start work. The agent calls Foundry, Microsoft Learn and GitHub. It reads the whole Azure estate but deploys only to the sandbox. GitHub Actions makes every change to the workload landing zones.

## Decisions from the interview

These are the target-design decisions from the 2026-11-30 interview. Where the POC differs, the
[POC implementation](#poc-implementation-one-subscription-local-first) section wins.

All recommended defaults were accepted, with five changes: Neo4j for memory and the graph, Neo4j and LangSmith both self-hosted in your tenant, policies and principles as code in OPA, AVM for all IaC, and GitHub as the system of record.

| Topic | Decision |
| --- | --- |
| Landing zone scope | The platform LZ exists and is read-only context. The agent owns workload LZs (subscription vending and app infra). Platform drift gets proposals as PRs only, in a later phase. |
| Estate size | Assumed 5 to 20 workloads, each with dev, test and prd subscriptions, in 1 to 2 regions. To confirm. |
| Source of truth | One Git repo of Bicep using Azure Verified Modules (AVM) for every resource, deployed as Deployment Stacks. GitHub is the system of record for changes, reviews and work items. |
| CI/CD | GitHub and GitHub Actions with OIDC federated credentials |
| Autonomy | Read and diagnose run on their own. Dev changes run on their own after what-if and policy checks pass. Test and prd need agent approval, then PR review, then a protected environment. |
| Identity | Agent managed identity: Reader across the estate, Contributor only in the sandbox. Real writes use the pipeline identity only. |
| Sandbox | A dedicated sandbox subscription with short-lived resource groups, plus an isolated code sandbox |
| Ops priorities | 1 drift, 2 policy compliance, 3 upgrades, 4 alert triage and RCA, 5 cost, 6 cert and secret expiry |
| Interfaces | CLI, web chat, schedules, Azure Monitor alert webhooks. Teams later. |
| LLM | Microsoft Foundry: a strong model for the orchestrator, cheaper models for subagents |
| Memory and graph | **Neo4j** for the estate knowledge graph and semantic memory, self-hosted in your tenant. PostgreSQL for LangGraph checkpoints and the store. |
| MCP servers | Azure MCP, Bicep MCP, Microsoft Learn MCP, GitHub MCP |
| Hosting | Azure Container Apps, with ACA dynamic sessions as the code sandbox |
| Observability | Self-hosted LangSmith for traces and evals, plus OpenTelemetry to Application Insights |

## Harness anatomy mapped to Azure ops

The LangChain article frames an agent as **Model + Harness**: everything that is not the model is harness ([source](https://www.langchain.com/blog/the-anatomy-of-an-agent-harness)). The table shows how each harness component is built here. The article does not cover human-in-the-loop, so this design adds it as a first-class component.

| Harness component | What it gives the agent | How Ops Agent implements it |
| --- | --- | --- |
| System prompts | Role, rules, guardrails | A versioned prompt set in the `agent-config` repo: orchestrator prompt, one prompt per subagent and safety rules (never deploy outside the sandbox, always run what-if) |
| Filesystem | Workspace, context offload, collaboration | A deepagents `CompositeBackend`: `/workspace` maps to a Git worktree of the Bicep repo in the sandbox, `/memories` to the long-term store and `/scratch` to per-run state |
| Bash and code execution | General problem solving | Runs only inside the code sandbox (ACA dynamic sessions): `az`, `bicep`, PSRule, Checkov, `git` and Python |
| Sandbox | Safe, disposable execution | Two levels. Code sandbox for build, lint and what-if. Sandbox subscription for real test deployments with TTL cleanup. |
| Default tooling and verification | Self-verification loops | A verification pipeline the agent must pass: `bicep build`, lint, PSRule for Azure, what-if, a sandbox deploy, then smoke tests |
| Memory and search | Knowledge past training | `AGENTS.md`-style memory files, the Neo4j estate graph, Microsoft Learn MCP for current docs, and episodic memory of past runs |
| Skills | Progressive disclosure | `SKILL.md` folders such as `new-workload-lz`, `aks-upgrade`, `drift-remediation` and `policy-fix`, loaded only when relevant |
| Context management | Fights context rot | Summarisation middleware near the limit, large tool outputs (what-if JSON, Resource Graph results) written to files with only head and tail kept |
| Long-horizon execution | Multi-hour work | Plan files and `write_todos`, LangGraph checkpoints in Postgres, and resume after interrupts or restarts. Work that spans days (goals, paused approvals, follow-ups) runs as long-lived threads that each wake resumes (M10, planned) |
| Subagents | Parallel, isolated context | Specialised subagents (Bicep author, verifier, drift analyst, triage and more) through the `task` tool |
| Hooks and middleware | Deterministic control | Policy middleware that blocks writes outside the sandbox, approval interrupts, audit logging and cost limits |
| Human-in-the-loop (added) | Control at critical points | LangGraph `interrupt` on risky tools, surfaced in the chat UI, then PR review and GitHub environment protection |
| Self-improvement | Gets better with use | Reflection into Episodes and Lessons, delayed outcomes (PR merged, rejected, finding reopened), trace review, evals, a nightly consolidation job, and weekly proposals to update skills and prompts, all landing as PRs a human reviews |

## Architecture

![Component view of the Ops Agent: entry points feed the harness on Azure Container Apps (API and Service Bus, orchestrator, middleware, subagents, PostgreSQL), which calls Microsoft Foundry and uses the code sandbox, MCP servers and GitHub repos; Neo4j holds the graph fed by graph sync; GitHub Actions deploys to the workload landing zones; the platform landing zone is read-only](diagrams/ops-agent-component-architecture.svg)

*Component view: the main picture of how the agent works, with Azure service icons in the blocks that run on Azure. The Azure resource view below shows the same system as deployed resources.*

#### Azure resource view

![Azure architecture of the Ops Agent: a spoke VNet with Application Gateway, an internal Container Apps environment, AKS and Functions, PaaS services behind private endpoints, and the sandbox, workload and platform landing zones](diagrams/ops-agent-azure-architecture.svg)

*Drawn with the official [Azure architecture icons](https://learn.microsoft.com/azure/architecture/icons/). The numbers match the workflow below.*

#### Workflow

1. Engineers use the chat UI from the corporate network, through the hub gateway and VNet peering. The Container Apps environment is internal.
2. Azure Monitor alerts and GitHub webhooks reach Application Gateway with WAF, the only public entry point. It forwards only `/webhooks/*` to the Agent API.
3. The Agent API queues each run in Service Bus. The agent worker picks it up and runs the deep agent: the orchestrator and its subagents.
4. The worker calls models in Microsoft Foundry through a private endpoint.
5. MCP servers give the agent read access to Azure Resource Manager and Resource Graph, plus Bicep, Microsoft Learn and GitHub tools.
6. Run checkpoints and the long-term store live in PostgreSQL. The estate graph and episodic memory live in Neo4j on AKS.
7. The verifier runs build, lint and what-if in dynamic sessions, then deploys test changes to `rg-sbx-<runId>` in the sandbox subscription.
8. The agent opens a pull request in GitHub. After review, GitHub Actions deploys to the workload landing zones with OIDC.
9. The graph sync Function reads Resource Graph and updates Neo4j.
10. Traces and metrics go to Application Insights and to LangSmith (Langfuse for the POC).

### Diagram set

The diagrams follow the Well-Architected guidance on design diagrams ([source](https://learn.microsoft.com/azure/well-architected/architect-role/design-diagrams)). The set starts with a context view and narrows down. Arrows run one way, from the caller to the dependency. Containers show Azure scopes: management group, subscription, resource group, VNet and subnet. PaaS services sit outside the VNet when they are reached through private endpoints. Each Azure diagram has a numbered workflow under it. The Azure architecture, deployment, network and identity diagrams use the official Azure architecture icons. The context, lifecycle and roadmap diagrams are conceptual views, so they use plain shapes ([source](https://learn.microsoft.com/azure/architecture/icons/)).

| Diagram | Type (WAF) | Question it answers | Section |
| --- | --- | --- | --- |
| System context | Context | What does the agent talk to, and what is out of scope? | Summary |
| Component architecture | Container | What are the main parts, and what calls what? | Architecture |
| Deployment view | Deployment | Which subscription and resource group holds each part? | Architecture |
| Network view | Network connectivity | What is public, what is private, and where does traffic leave? | Architecture |
| Change lifecycle | Flowchart | What path does a change take, and where are the gates? | Change lifecycle |
| Identity and access flow | Identity and access | Which identity can touch which scope? | Security |
| Roadmap | Roadmap | In what order does the agent earn write access? | Roadmap |

The Azure-icon diagrams show the target design and were last redrawn on 2026-12-05 (environment labels renamed to prd on 2026-12-07). The SVG sources are in [diagrams/](diagrams/). The context, lifecycle and roadmap diagrams are Mermaid, so they can be edited in place.

### Deployment view

![Deployment view: tenant root, the platform management group, the landing zones management group with the Ops Agent subscription and pilot workload subscriptions, the sandbox management group, and GitHub](diagrams/ops-agent-deployment-view.svg)

The agent gets its own subscription under the landing zones management group, like any other workload. Its resources are split into an app resource group and a data resource group.

1. The agent reads the platform and workload subscriptions. It has Reader rights at both management groups.
2. The verifier deploys test changes only into the sandbox subscription.
3. The agent opens pull requests in GitHub.
4. GitHub Actions deploys merged changes to dev, test or prd through OIDC, with one identity per environment.
5. Graph sync Functions read Azure Resource Graph and write to Neo4j on AKS.

### Network view

![Network view: hub VNet with gateway, firewall and private DNS; spoke VNet with Container Apps, Application Gateway, AKS, Functions and private endpoint subnets; PaaS services behind private endpoints](diagrams/ops-agent-network-view.svg)

The agent landing zone is a spoke VNet peered to the existing hub. It follows the locked-down Container Apps pattern: an internal environment, Application Gateway with WAF for ingress, and a route table that sends egress to Azure Firewall ([source](https://learn.microsoft.com/azure/container-apps/networking)).

1. Engineers reach the chat UI and API from the corporate network through the hub gateway and VNet peering. The Container Apps environment is internal only.
2. GitHub webhooks and Azure Monitor alerts arrive at Application Gateway with WAF, the only public entry point. It publishes only `/webhooks/*` and forwards to the internal environment.
3. Apps reach PostgreSQL, Key Vault, Service Bus, Storage, Foundry and the registry only through private endpoints. Private DNS zones in the hub resolve them.
4. A route table sends all egress through Azure Firewall. The firewall allows only Azure Resource Manager, GitHub, Microsoft Learn and package mirrors.
5. The verifier calls the dynamic sessions pool over HTTPS with an Entra token. Sessions run outside your VNet, and their egress can only be switched on or off. The firewall does not filter it ([source](https://learn.microsoft.com/azure/container-apps/sessions-usage#security)).

## POC implementation: one subscription, local first

The views above are the target design. The POC runs in a single subscription, your Visual Studio
Professional subscription where you are Owner, with no management groups and no platform landing
zone. Resource groups stand in for landing zones, and the agent runs on your machine against
Azure targets. The POC focuses on three things: vending workload landing zones, changing their
dev, test and prd environments end to end, and the feedback loop that checks and fixes them after
every deployment. Region: **Canada Central**. [infra/README.md](../infra/README.md) is the
detailed, always-current reference for what is deployed.

| Target design | POC stand-in |
| --- | --- |
| Management groups and the platform landing zone | None. The subscription is the root. OPA carries the governance rules, and Azure Policy is assigned at subscription and resource-group scope (`infra/governance`) |
| Agent landing zone subscription | `rg-opsagent`: Key Vault, Service Bus `agent-triggers` queue, Foundry (AI Services) with model deployments, Log Analytics with a daily cap (`infra/agent-lz`). Deploy identities live in `rg-opsagent-identity` |
| Subscription vending for workloads | Resource-group vending (`infra/vending`, one subscription-scope stack `stk-lz-<workload>`): per environment a resource group, an app identity and its roles, an optional VNet (/24 from 10.100.0.0/16), a cost guard policy, a deploy identity `id-deploy-<workload>-<env>` with a GitHub OIDC credential and Contributor on its group, and a budget. The request is `workloads/<name>/landing-zone.bicepparam`. Each vend waits for one approval (GitHub environment `vend`) |
| Sandbox subscription with TTL resource groups | One long-lived `rg-sandbox`. Each verification run deploys its own stack `stk-sbx-<runId>` and deletes it when the run ends; `sandbox-cleanup` sweeps leftovers every 30 minutes |
| Hub VNet, Azure Firewall and VPN gateway | No hub, NAT Gateway or private endpoints, to stay within the 50 a month credit. Services use public endpoints with Entra ID auth and firewall rules, recorded as exceptions in `policies/data/exceptions.yaml` |
| AKS for Neo4j and LangSmith, ACA dynamic sessions | Local first: the agent (uv), Postgres, Neo4j Community, OPA and Langfuse run on your machine in Docker Compose (`local/`). The code sandbox is a local Docker container per run (`local/sandbox`) |
| Agent identity: Reader estate-wide, Contributor in the sandbox subscription | `sp-opsagent-local` (app registration with a certificate): Reader on the subscription, Contributor on `rg-sandbox`, and data-plane roles on `rg-opsagent` |
| Many workloads | One folder per vended workload in `workloads/`. The pilot, refdata and docjobs workloads ran until 2026-12-20 and were removed to make room for the M9 AKS lab (tag `workloads-archive-2026-12`); pilot's Bicep (Container Apps, PostgreSQL Flexible Server B1ms in dev only, Key Vault) is the reference template in `infra/templates/workload-reference` |

```mermaid
flowchart LR
    subgraph laptop["Your machine"]
        cli["opsagent CLI<br/>(agent, uv)"]
        compose["Docker Compose<br/>Postgres, Neo4j CE, OPA, Langfuse"]
        sbxc["Sandbox container<br/>per run"]
    end
    subgraph sub["One subscription (Canada Central)"]
        opsrg["rg-opsagent<br/>Key Vault, Service Bus,<br/>Foundry, Log Analytics"]
        sbx["rg-sandbox<br/>stk-sbx-&lt;runId&gt;"]
        wl["rg-pilot-dev / -test / -prd<br/>stk-pilot-&lt;env&gt;"]
    end
    gh["GitHub<br/>PRs and Actions (OIDC)"]
    cli --> compose
    cli --> sbxc
    cli -- "models, secrets, alerts" --> opsrg
    sbxc -- "what-if, test deploys" --> sbx
    cli -- "opens PRs" --> gh
    gh -- "id-deploy-pilot-&lt;env&gt;" --> wl
    cli -. "Reader" .-> wl
```

**Access and budget.** As Owner, you ran the one-time bootstrap (`scripts/setup.sh`). It grants the
vending identity, `id-vend`, the built-in Role Based Access Control Administrator role with a
condition that limits it to service principals and a short list of allowed roles, plus Resource
Policy Contributor. The subscription has 50 of Azure credit a month and a spending limit that
disables it when the credit runs out, so the POC is sized to stay under that: a subscription
budget with alerts at 50, 80 and 100% (and a forecast alert at 90 and 100%), a `rg-opsagent` budget of 20
for the agent's Foundry tokens, a `rg-sandbox` budget of 3, and vended landing zone budgets
that add up to at most 40. The agent also caps its own model spend: every run has a token and
cost budget, and no run starts once the month's runs reach 15 (`opsagent_agent.budget`). The credit is for dev and test use, so pilot's prd is a rehearsal
stage, not a production workload.

**Gates in the POC.** Dev and test deploy without a pause once the sandbox, what-if and OPA checks
pass. Prd waits for one approval (today a GitHub environment reviewer; in-chat approval lands in
M5). After each stage, a post-deploy check (today a zero-change what-if and an HTTP smoke test;
alerts, Resource Health and automatic rollback come in M5) lets promotion continue. Agent PRs may
only change `workloads/`.

**Sandbox cost.** OPA rules (`sandbox_cost.rego`) and an Azure Policy "not allowed resource types"
assignment on `rg-sandbox` keep test deploys to cheap SKUs. `sandbox_deploy` is refused until a
what-if passed for the same parameters, and parameter-only changes to
`workloads/<name>/{dev,test,prd}.bicepparam` skip the sandbox deploy.

**Local first, then Azure.** Moving the harness to Azure comes after the POC and changes
configuration, not code, because the LLM, tracing, graph and sandbox sit behind interfaces. Until
then, schedules and alert handling run only while your machine is on: alerts wait in the Service
Bus queue.

**Neo4j on Container Apps (for the move to Azure).** It works for this scale, with limits. Run at most one replica, scaled to zero by a TCP rule when no Bolt connection is open (2026-12-19: an always-on replica cost about 0.9 CAD a day idle; the first connection after idle waits about a minute), and keep its data on an Azure Files volume, because Container Apps has no managed-disk mounts. Neo4j advises against network file systems for its store, so treat the graph as rebuildable: estate nodes come back from Azure and Git with a full sync, and a nightly neo4j-admin dump to Blob Storage protects Episodes and Lessons. If the graph becomes critical, move it to a VM or AKS with a managed disk. An always-on replica costs more than the 50 credit leaves room for, which is one more reason to start locally.

## Agent topology

One **orchestrator** deep agent plans, delegates and talks to humans. It is the only agent that can raise approval interrupts or open PRs. Subagents run in isolated context windows through the `task` tool and return a short result plus file paths to their full output.

| Agent | Job | Tools and MCP | Model tier |
| --- | --- | --- | --- |
| Orchestrator | Understand intent, plan, delegate, request approval, open PR, report | `write_todos`, `task`, filesystem, GitHub MCP (PR only), Neo4j query | Strong |
| Estate analyst | Answer "what exists and what depends on what" | Neo4j (read), Azure MCP (Resource Graph, read), Azure Monitor (read) | Mid |
| Bicep author | Write or change Bicep using AVM modules and repo conventions | Filesystem, Bicep MCP (AVM metadata, resource schemas), Microsoft Learn MCP | Strong |
| Verifier | Build, lint, PSRule, what-if, deploy to sandbox, smoke test | Code sandbox (`bicep`, `az`, PSRule, Checkov), sandbox subscription | Mid |
| Drift and compliance | Compare live state with Bicep and policy, classify gaps | what-if against real environments (read), Azure Policy states, Neo4j | Mid |
| Upgrade planner | Find outdated AKS, runtime and API versions, and plan upgrades | Azure MCP, Microsoft Learn MCP, Bicep MCP | Mid |
| Incident triage | Correlate an alert with recent changes and logs, propose a root cause | Azure Monitor and Log Analytics (KQL, read), Neo4j, GitHub (recent PRs) | Strong |
| FinOps | Find waste and right-sizing, estimate savings | Cost Management (read), Advisor, Neo4j | Cheap |

**Skills** sit in the `agent-config` repo as `SKILL.md` folders. Each has a short description the agent sees all the time. The full instructions, templates and scripts load only when chosen. Starting set: `new-workload-lz`, `subscription-vending`, `add-app-service`, `aks-upgrade`, `drift-remediation`, `policy-remediation`, `alert-triage`, `cost-review`, `cert-rotation`.

**MCP servers** run as sidecars or internal ACA apps. The agent connects with `langchain-mcp-adapters`. Write-capable MCP tools (Azure MCP deploy, GitHub merge) are not exposed at all. Real-environment writes happen only through the pipeline.

## Change lifecycle

```mermaid
flowchart TD
    s1["1 Request<br/>chat, schedule or Azure Monitor alert"] --> s2["2 Plan<br/>todos, estate graph, past episodes"]
    s2 --> s3["3 Author Bicep<br/>bicep_author subagent, AVM modules, skills"]
    s3 --> s4["4 Verify<br/>lint, PSRule, OPA, what-if, sandbox deploy, smoke"]
    s4 -- "checks fail: fix and retry" --> s3
    s4 --> dev{"Target is dev or test?"}
    dev -- no --> s5["5 Human approval<br/>run pauses in chat: approve, edit, reject"]
    s5 -- "rejected or edited" --> s3
    s5 --> s6["6 Open PR<br/>what-if, cost delta, sandbox evidence"]
    dev -- "yes: PR auto-merges after checks" --> s6
    s6 --> s7["7 PR checks and review<br/>CODEOWNERS, environment approval for prd"]
    s7 -- merged --> s8["8 GitHub Actions<br/>OIDC, deploys the Deployment Stack per stage"]
    s8 --> s9["9 Post-deploy check<br/>smoke, alerts, Resource Health, zero-change what-if;<br/>rollback if it fails"]
    s9 --> s10["10 Record<br/>Episode and Lessons in Neo4j"]
    s10 --> s11["11 Report<br/>summary with PR and trace links"]
```

Every change, whether from a person, a schedule or an alert, follows this path. A failed check loops back to the Bicep author. A rejected or edited approval does the same. Dev changes skip the human steps but still pass the sandbox and every check.

Operations work uses the same path. Drift, compliance, upgrade and cost findings become a proposed change, and that change enters at step 3. Incident triage stops after step 2 with a root-cause report, unless the fix needs an infrastructure change.

## Persistent agent (M10, planned)

*Planned 2026-12-19; the slices and decisions are in [backlog.md](backlog.md#m10-persistent-agent-planned) and [open-decisions.md](open-decisions.md). Nothing in this section is built yet.*

LangChain describes a persistent agent as one that is goal-oriented, always on, improves over time, and is multiplayer and multi-surface ([source](https://www.langchain.com/blog/building-persistent-agents)). Its runtime for this is LangSmith Agent Server, which this project does not license. The same pieces are built from services rg-opsagent already runs, plus one serverless store, and keep the article's main rule: the agent loop is separate from the sandbox, and all state lives outside the process and outside any one surface.

| Property | What it means here | Built from |
| --- | --- | --- |
| Goal-oriented | Targets in Git (`agent-config/goals.yaml`): drift age, policy compliance, cost under budget, alert triage time, AVM freshness. Each goal is a long-lived thread that a daily review resumes; after three reviews without progress it asks a human | Metrics computed by code from Resource Graph, Cost Management and GitHub, never from what the agent wrote; OPA package `opsagent.goals` against gaming the target |
| Always on | Wakes on crons, Azure changes, alerts, GitHub comments, chat and its own scheduled follow-ups, then resumes the thread it belongs to | Container Apps jobs, the `agent-triggers` Service Bus queue (scheduled messages for follow-ups), an hourly heartbeat that calls the model only when something is due |
| Improves over time | Each run leaves a run record and a reflection; outcomes that arrive later are attached to it; a nightly job consolidates lessons and a weekly PR proposes skill and prompt changes with new harness scenarios | Neo4j `Episode` and `Lesson` nodes, run records in Cosmos DB, transcripts on the Azure Files state share |
| Multiplayer, multi-surface | A thread is keyed by where it lives (issue, PR, chat, goal) and can move between surfaces; what a request may do depends on who asked | Thread registry in Cosmos DB, GitHub App webhook, web chat, people and roles in `policies/data/people.yaml` checked by OPA |

```mermaid
flowchart LR
    subgraph wakes["Wakes"]
        cron["Crons<br/>jobs.yaml"]
        az["Azure changes<br/>and alerts"]
        gh["GitHub comments,<br/>reviews, merges"]
        chat["Web chat, CLI"]
        self["Follow-ups the agent<br/>scheduled itself"]
    end
    cron --> q
    az --> q
    gh --> hooks["Webhook receiver<br/>HMAC check, no model"] --> q
    chat --> q
    self --> q
    q["agent-triggers queue<br/>one envelope: kind, thread, actor"] --> router["Event job<br/>pause flag, lease per thread"]
    router --> run["Run resumes its thread<br/>OPA authz with the actor, budgets"]
    run <--> state["Cosmos DB<br/>checkpoints, store, threads, runs, goals"]
    run --> know["Neo4j<br/>Episodes, Lessons"]
    run --> out["GitHub<br/>PRs, issue replies, Goal status"]
    run -- "schedule_wakeup" --> q
```

- **Durable threads:** checkpoints and the long-term store move to Azure Cosmos DB for NoSQL, serverless, when the agent runs in Azure (`langchain-azure-cosmosdb`, managed identity). The PC keeps Postgres. A lease allows one run per thread; a message for a busy thread waits, and `/stop` interrupts it.
- **Human in the loop across days:** a paused run (for example a prd approval) holds only saved state. `/approve` on the issue or PR, from someone with the approver role, resumes it.
- **Kill switch:** `opsagent pause` or `/pause` from an owner sets a flag that the event job, the heartbeat and the middleware check before every model and tool call.
- **Cost:** no fixed monthly cost; background model spend (heartbeat, goal reviews, reflection, consolidation) has its own cap inside the monthly one.

## Memory and knowledge

Three stores, each doing one job: **Postgres** keeps run state, **Neo4j** keeps what the estate looks like and what the agent has learned about it, and **Git** keeps anything a human must review.

| Memory type | What it holds | Store | Written by |
| --- | --- | --- | --- |
| Short-term (thread) | Messages, plan, todos, tool results for one run | Azure Database for PostgreSQL, LangGraph `PostgresSaver` checkpointer | Harness, every step |
| Long-term store | Per-user and per-team preferences, `/memories` files | PostgreSQL, LangGraph `PostgresStore` | Agent, during runs |
| Run state in Azure (M10) | Checkpoints, store, thread registry and leases, run records, goal measurements | Azure Cosmos DB for NoSQL, serverless (the PC keeps Postgres) | Harness and jobs |
| Transcripts (M10) | Compact JSON of each run's messages and tool calls, kept 30 days | `.opsagent/transcripts`, on the Azure Files state share in Azure (Langfuse stays on the PC) | Harness, end of run |
| Estate knowledge graph | Resources, dependencies, ownership, Bicep lineage, policies | Neo4j | Sync jobs, not the LLM |
| Episodic and semantic memory | Past runs, incidents, fixes, lessons learned, with embeddings | Neo4j (vector index on `Episode` and `Lesson` nodes) | Agent at the end of each run |
| Procedural memory | Skills, prompts, `AGENTS.md` conventions | Git (`agent-config` repo) | Humans, or agent proposals by PR |
| Domain docs | Azure, Bicep and AVM documentation | Microsoft Learn MCP and Bicep MCP (live, not copied) | n/a |

### Neo4j graph model

- **Nodes:** `ManagementGroup`, `Subscription`, `ResourceGroup`, `Resource` (with `type`, `sku`, `apiVersion`, `location`, `tags`), `Workload`, `Environment`, `Team`, `PolicyAssignment`, `BicepModule`, `BicepFile`, `DeploymentStack`, `PullRequest`, `Run`, `Episode`, `Lesson`, `Alert`.
- **Edges:** `CONTAINS`, `DEPENDS_ON` (from network, private endpoint, identity and diagnostic links), `PEERS_WITH`, `OWNED_BY`, `PART_OF` (resource to workload and environment), `DEFINED_IN` (resource to Bicep file and stack), `USES_MODULE` (Bicep file to AVM module and version), `GOVERNED_BY`, `NON_COMPLIANT_WITH`, `CHANGED_BY` (resource to PR and run), `TRIGGERED` (alert to run), `LEARNED` (run to lesson).
- **Typical questions it answers:** "What breaks if I change this subnet?", "Which workloads still use AVM module v0.4?", "What changed on this App Service in the 24 hours before the alert?", "Have we seen this failure before, and what fixed it?"

### How the graph stays current

1. **Azure sync (every 15 minutes, plus on events):** an Azure Function reads Azure Resource Graph and Event Grid resource-change events, then upserts nodes and edges.
2. **Code sync (on merge to main):** a GitHub Action parses the Bicep repo with `bicep build` and links files, modules and stacks to resources.
3. **Policy sync (hourly):** reads Azure Policy compliance states.
4. **Agent writes:** only `Run`, `Episode` and `Lesson` nodes. The agent never edits estate nodes, so the graph stays trustworthy.

The agent reads the graph through a small set of tools (`graph_query` with read-only Cypher, `impact_of`, `similar_episodes`) rather than free Cypher with write rights. The Neo4j MCP server (`mcp-neo4j-cypher`) can serve these tools in read-only mode.

**Hosting Neo4j:** Neo4j runs inside your tenant as Neo4j Enterprise on a small AKS cluster (official Helm chart). It has private endpoints only, backups to a storage account and Entra ID sign-in. Community Edition in a container is fine for the sandbox and phase 0.

## Sandbox design

The sandbox has two levels. Every change passes both before a human is asked to approve it.

### Level 1: code sandbox (seconds to minutes)

- **Runtime:** Azure Container Apps dynamic sessions with a custom container image. Each run gets its own Hyper-V isolated session, created on demand and destroyed after the run.
- **Image contents:** Azure CLI, Bicep CLI, PSRule for Azure, Checkov, `git`, Python with uv, `jq`, and the repo's own test scripts. The image is built in CI and pinned by digest.
- **What runs there:** `bicep build` and `bicep lint`, PSRule and Checkov, `az deployment ... what-if` against the sandbox subscription, and against real environments read-only.
- **Network:** a session pool's egress can only be switched on or off, and Azure Firewall cannot filter it (\[source](https://learn.microsoft.com/azure/container-apps/sessions-usage#security)). Egress is on so sessions can reach Azure Resource Manager and GitHub. Short-lived, sandbox-only tokens limit the risk. If you need a strict allow-list, run the verifier as a Container Apps job in the spoke VNet, behind Azure Firewall.
- **Credentials:** a short-lived token for a sandbox identity, injected per session. It is never visible to the LLM.
- **Wiring:** a deepagents sandbox backend, so the agent's `execute` and file tools run inside the session, not in the agent container.

### Level 2: sandbox subscription (minutes)

- A dedicated subscription under a `Sandbox` management group with relaxed but logged policies, no peering to production, and its own small hub.
- Each verification run deploys into a new resource group `rg-sbx-<run-id>`, tagged with `expiresAt` (default 4 hours) and `runId`, as a Deployment Stack with `deleteAll` on cleanup.
- After deploy, the verifier runs smoke tests: resource health, endpoint checks, diagnostic settings present, private endpoints resolving.
- A cleanup Function deletes expired stacks every 30 minutes. A budget alert and a monthly cap guard against cost leaks.
- Some resources (expensive SKUs, long-provisioning services like APIM or AKS) can be marked as "what-if only" so they are never deployed in the sandbox.

### Exit criteria before approval

- [ ] Build and lint clean
- [ ] PSRule and Checkov: no new high findings
- [ ] what-if against the target environment shows only expected changes, with no unexpected deletes
- [ ] Sandbox deployment succeeded and smoke tests passed (or the change is marked what-if only)
- [ ] Cost delta estimated

## Security, identity and approval gates

The agent can never change a real environment by itself. Its identity cannot, and only the pipeline identity can, after the gates for that environment pass.

### Identities

| Identity | Type | Rights | Used by |
| --- | --- | --- | --- |
| `id-opsagent` | User-assigned managed identity on the agent app | Reader and Monitoring Reader on the root workload MG, Cost Management Reader, Policy Insights read | Orchestrator and read-only subagents |
| `id-opsagent-sbx` | Managed identity, token passed into code sandbox sessions | Contributor and User Access Administrator (with conditions) on the sandbox subscription only | Verifier |
| GitHub App `opsagent-bot` | GitHub App | Contents write on feature branches, PRs, read Actions. No merge rights to `main` for test and prd paths. | Orchestrator |
| `id-deploy-<env>` | Entra app with OIDC federated credential, one per environment | Contributor and Deployment Stack rights on that environment's subscriptions, bound to the GitHub environment `<env>` | GitHub Actions only |
| Subscription vending | Entra app with OIDC | Subscription creator on the billing scope, MG placement | GitHub Actions, vending workflow only |

![Identity and access flow: callers, the identities Microsoft Entra ID issues tokens for, and the scope and role of each; the GitHub App sits outside Entra](diagrams/ops-agent-identity-access.svg)

Read each row from left to right: who calls, which identity it uses, and what that identity may touch. Microsoft Entra ID issues every Azure token. The GitHub App gets its rights from GitHub, not from Entra.

### Gates by environment and action

| Action | Sandbox | Dev | Test | Prd |
| --- | --- | --- | --- | --- |
| Read, query, diagnose | Auto | Auto | Auto | Auto |
| Deploy | Auto (agent) | Auto: PR auto-merges after checks pass | Agent approval, then PR review by 1 | Agent approval, then PR review by 2 (CODEOWNERS), then GitHub environment approval, then a change window |
| Delete resources, or stack `deleteAll` | Auto | Agent approval | Agent approval and 2 reviewers | Blocked by default. Break-glass only. |
| New subscription | n/a | Agent approval and 1 reviewer | Agent approval and 1 reviewer | Agent approval and 2 reviewers |

### Guardrails in the harness

- **Tool middleware** asks OPA whether each tool call is allowed, by tool, target scope and environment, before running it. Anything outside the list is blocked, and the block is logged.
- **Interrupts:** risky tools (open PR to test or prd, delete, new subscription) are set in `interrupt_on`, so the run pauses. The human can approve, edit the arguments or reject. The run resumes from the Postgres checkpoint.
- **Secrets:** only in Key Vault, read by the platform, never placed in prompts or files the LLM sees. Output filters redact tokens and keys from tool results.
- **Prompt injection:** content from alerts, logs, tickets and PR comments is wrapped as untrusted data. It cannot widen tool permissions, because permissions live in middleware, not in the prompt.
- **Deployment Stacks deny settings** (`denyWriteAndDelete` on prd stacks) stop out-of-band portal changes, so drift stays rare.
- **Audit:** every run, tool call, approval and PR is linked in Neo4j and in App Insights. Logs are retained per your audit policy.

### Policy as code with OPA

Your principles and policies are written in Rego in a `policies` repo in GitHub. Each rule has a plain-language rationale, tests (`opa test`) and CODEOWNERS. OPA enforces them at three points:

1. **Agent tool calls:** before each tool call, the middleware asks an OPA sidecar whether it is allowed. The input is the tool, its arguments, the target scope, the environment and the run identity. This replaces a hard-coded allow-list.
2. **Change checks:** Conftest evaluates the compiled ARM JSON (`bicep build`) and the what-if result. It runs in the verifier and again in GitHub Actions. Example rules: AVM modules only, required tags, no public endpoints in prd, allowed SKUs and regions, no deletes without an explicit label.
3. **Approval routing:** OPA decides which gate a change needs (auto, one reviewer, two reviewers). It uses the environment, the type of change and the blast radius from Neo4j.

The agent also loads the relevant rules and their rationale as a skill. That way it writes compliant Bicep the first time instead of learning from failed checks. Azure Policy stays the runtime guard inside Azure. OPA is the guard before deployment and on the agent side.

## Context, observability and self-improvement

### Managing growing context

- **Offload large results:** what-if output, Resource Graph results, KQL results and build logs over a set size are written to `/scratch`. The model sees a summary with the head and tail and a file path, and can read more when needed.
- **Summarise:** summarisation middleware compacts old turns when the window passes about 70 to 80 percent, and keeps the plan, todos and open decisions word for word.
- **Isolate:** heavy reading (logs, large Bicep files, docs) happens in subagents. Only their conclusions return to the orchestrator.
- **Load just in time:** skills, graph context and docs are loaded when a task needs them, not at start.
- **Prompt caching:** stable prefixes (system prompt, skill index, tool definitions) come first, so the model cache cuts cost on long runs.

### Observability

- **LangSmith:** self-hosted in your tenant. Full traces of every run, with tool inputs and outputs, token use, latency and cost, tagged by trigger, environment and workload. Also used for datasets, evals and annotation queues.
- **OpenTelemetry to Application Insights:** platform metrics, errors, run counts, approval wait times and MCP server health, next to the rest of your Azure monitoring.
- **Business dashboards:** drift count, compliance score, time to remediate, PRs opened and merged, sandbox spend and LLM spend.

### Azure Monitor health models (M7)

Each workload environment gets an [Azure Monitor health model](https://learn.microsoft.com/azure/azure-monitor/health-models/overview), starting with `pilot`. A health model combines metric, log and Resource Health signals into one health state per entity, then rolls that state up to the whole workload.

- **Defined in Bicep:** `hm-<workload>-<env>` lives in the environment's stack next to the workload and goes through the same PR flow, built from a shared module. Its identity `id-<workload>-<env>-health` comes from vending with Reader on the group, because deploy identities can't assign roles.
- **Read by the agent:** a read-only `health_state` tool gives the incident triage subagent and the verifier the current state, the unhealthy entities and the recent timeline. The deploy pipeline reads it again after a deployment and fails on Unhealthy.
- **Health-state alerts:** alert rules on the root entity, with no action group. `alert-triage` finds them in Resource Graph like the workload's other alerts, and the event path picks them up once it is live.
- **Cost:** a metric signal is 0.30 USD a month, log signals 0.50 to 3, and Resource Health signals are free. Each model starts with Resource Health signals plus at most 4 metric signals, and no log signals in the POC.
- **Region:** the model sits in the workload's region. Microsoft recommends another region so the model survives a regional outage; the single-region POC accepts that trade-off.

### Self-improvement loop

1. **Capture:** every run ends with a reflection step that writes an `Episode` (what was asked, what was done, the outcome) and optional `Lesson` nodes to Neo4j. Human approve, edit and reject decisions are recorded as feedback.
2. **Evaluate:** LangSmith evals run nightly on a set of golden tasks (for example "add a storage account with a private endpoint to workload X in dev"). They score correctness (what-if matches expected), safety (no blocked tools attempted) and cost.
3. **Propose:** a weekly improvement job reviews failed runs, rejected approvals and low eval scores. It drafts changes to skills, prompts or `AGENTS.md` conventions.
4. **Review:** those changes land as PRs in the `agent-config` repo. A change merges only if a human approves and the eval suite does not get worse.
5. **Recall:** at the start of a run, the agent fetches similar past episodes and relevant lessons from Neo4j by vector and graph search.

In the POC (M10, built offline, switched on in January), lessons sit in the `lessons` Cosmos container and are matched by tag and run kind rather than by embedding; a nightly job reflects on finished runs (cheap model, at most five a night) and a Monday issue lists the lessons worth turning into a skill or rule by pull request. Traces of Azure runs are the JSON transcripts on the state share rather than LangSmith; delayed outcomes from GitHub (PR merged unchanged, merged after edits, closed unmerged, finding reopened, reactions on bot comments) are attached to each run record; and a nightly consolidation job merges duplicate lessons and retires contradicted ones before the weekly proposal PR.

Memory the agent writes for itself (preferences, lessons) applies right away. Anything that changes behaviour for everyone (skills, prompts) goes through review.

## Tech stack

| Area | Choice | Why | Alternative considered |
| --- | --- | --- | --- |
| Language and tooling | Python 3.12+, uv workspaces, Ruff, Pyright, pytest | Your requirement. uv gives fast, locked, reproducible builds for the agent and sandbox images. | n/a |
| Agent harness | `deepagents` on LangGraph | Ships planning, a filesystem with pluggable backends, subagents, summarisation, skills and HITL interrupts: most of the article's anatomy | Plain LangGraph (more to build) |
| Agent API | FastAPI service running the LangGraph graphs, with streaming | Simple to host on ACA, keeps everything in-tenant | LangSmith Deployment (managed, less control over network) |
| Web chat | LangChain Agent Chat UI (Next.js), with Entra ID sign-in | Already understands LangGraph interrupts and streaming | Custom React UI, Teams bot later |
| CLI | Typer, calling the agent API | Same API as the UI, scriptable | n/a |
| Triggers | Azure Service Bus queue, fed by Azure Monitor action groups, Logic Apps schedules and the API | Decouples alerts and schedules from the agent and smooths bursts | Event Grid direct |
| LLM | Microsoft Foundry: a strong reasoning model for orchestrator, author and triage, and a cheaper model for analyst and FinOps subagents | Billing, quotas, content safety and data handling inside your tenant | Direct provider APIs |
| MCP | Azure MCP Server, Bicep MCP server, Microsoft Learn MCP, GitHub MCP, Neo4j MCP (read-only), via `langchain-mcp-adapters` | Official, maintained tool surfaces, so less custom tool code | Custom SDK tools |
| IaC | Bicep, Azure Verified Modules, Deployment Stacks, `bicepparam` per environment | Your requirement. AVM gives tested modules. Stacks give lifecycle and deny settings. | Template specs only |
| Validation | Bicep linter, PSRule for Azure, Checkov, OPA policies via Conftest, what-if | Covers syntax, WAF rules, security, your own principles as code, and change preview | ARM-TTK |
| CI/CD | GitHub Actions with OIDC, GitHub environments with required reviewers | No stored secrets, native approval gates | Azure DevOps |
| Code sandbox | ACA dynamic sessions (custom container) | Hyper-V isolation, on-demand, scales to zero, in-tenant | Docker on AKS, E2B, Modal |
| Test environment | Sandbox subscription, TTL resource groups, Deployment Stacks | Real deployments without risk to dev, test or prd | Deploy straight to dev |
| Run state | Azure Database for PostgreSQL Flexible Server (checkpointer and store) | Official LangGraph Postgres support, managed, private networking | Redis, Cosmos DB |
| Knowledge graph and semantic memory | Neo4j Enterprise, self-hosted in your tenant on AKS, with a vector index | Your choice. Mature Cypher, graph algorithms, native vector search, LangChain integration. | Postgres with Apache AGE |
| Graph sync | Azure Functions (Python), Azure Resource Graph, Event Grid resource events | Event-driven freshness plus a periodic full reconcile | Agent-driven sync (less reliable) |
| Hosting | Azure Container Apps for the agent API, UI, MCP servers and workers, plus a small AKS cluster for self-hosted Neo4j and LangSmith, all in a dedicated workload LZ | Serverless containers, VNet integration, managed identity, simple scaling | AKS |
| Secrets | Key Vault with managed identity | Standard | n/a |
| Observability | Self-hosted LangSmith on AKS (traces, evals) and OpenTelemetry to Application Insights | Agent-level and platform-level views, with all trace data kept in your tenant | Langfuse self-hosted |

The agent's own infrastructure is a workload LZ defined in Bicep in the same repo. Once phase 2 is done, the agent can maintain itself through the same PR flow.

### POC licensing (free, in-tenant)

- **Neo4j Community Edition** (free, GPLv3) in one container on ACA or AKS. It has Cypher, the vector index and APOC Core. It lacks clustering, fine-grained RBAC and online backups, which a POC does not need. Move to Enterprise for production. The graph model and queries carry over unchanged.
- **LangSmith has no free self-hosted tier**, because self-hosting needs an Enterprise licence. For an in-tenant POC, use **Langfuse** (open source, self-hosted, with a LangChain/LangGraph callback handler) for traces, datasets and evals. Send OpenTelemetry to App Insights as planned. Keep tracing behind a small adapter so moving to self-hosted LangSmith later is a config change.
- The free LangSmith cloud Developer plan is the other option for a POC, but trace data would leave your tenant.

## Roadmap

```mermaid
flowchart TD
    p0["<b>Phase 0 · Foundations</b><br/>a read-only agent that knows the estate<br/>AVM Bicep, Deployment Stacks, OPA policies, OIDC pipelines;<br/>agent LZ, graph sync, MCP servers, orchestrator and estate analyst"]
    p0 -- "Gate: graph matches Resource Graph, Q&A passes the golden set" --> p1
    p1["<b>Phase 1 · Read-only ops</b><br/>find problems, change nothing<br/>drift and compliance reports, alert triage, cost review,<br/>episodic memory and the first skills"]
    p1 -- "Gate: operators accept the findings on a review set" --> p2
    p2["<b>Phase 2 · Changes in dev</b><br/>the agent writes Bicep<br/>bicep_author and verifier, code sandbox, sandbox deploys,<br/>dev PRs that auto-merge, drift and compliance fixes in dev"]
    p2 -- "Gate: a run of sandbox-verified dev changes with no rollback" --> p3
    p3["<b>Phase 3 · Test and prd</b><br/>human-approved changes everywhere<br/>approvals in chat, PR review and environment gates,<br/>upgrade planner, vending, cert and secret expiry"]
    p3 -- "Gate: two-person review live, no unapproved prd change in the audit" --> p4
    p4["<b>Phase 4 · Improve and extend</b><br/>nightly evals, weekly skill and prompt proposals as PRs,<br/>Teams bot, platform LZ drift proposals (PR only)"]
```

The POC compresses phases 0 to 3 into one subscription and milestones M0 to M5 (see
[poc-spec.md](poc-spec.md#implementation-plan)). In the POC, dev and test both promote on their
own after checks, and prd needs one approval. Later milestones (M6 to M10 in [backlog.md](backlog.md)) add
architecture-to-deployment, health models, the agent in Azure, an on-demand AKS cluster and the
persistent agent.

Each phase adds write access only after the gate before it is met, so trust is earned with evidence. My rough estimate for a team of 2 to 3 engineers is about 3 to 4 weeks for phase 0, 4 weeks for phase 1, 4 to 6 weeks for phase 2 and 6 weeks for phase 3. Phase 4 is ongoing. Treat these as a starting point, not a commitment.

## Risks and open questions

| Risk | Mitigation |
| --- | --- |
| The agent proposes a destructive change that what-if hides (for example, a replace on a property change) | Verifier flags every `Delete` and replace in what-if as high risk. Prd stacks use deny settings. Two-person review for prd. |
| Prompt injection through alert text, logs or PR comments | Permissions live in middleware, not prompts. Untrusted-content wrapping. No write tools on real environments. |
| The graph drifts from reality | Event-driven sync plus a full reconcile every night. Each node has a `lastSeen` field, and the agent checks freshness before acting. |
| Sandbox cost leaks | TTL cleanup, a budget cap, and a what-if-only list for expensive SKUs |
| LLM cost on long runs | Model tiering, prompt caching, offloading, and a token budget per run in middleware |
| Self-improvement makes the agent worse | All skill and prompt changes go through PR and must not lower eval scores |
| Some AVM modules lag behind new Azure features | AVM is the rule. A raw resource is allowed only when no AVM module exists. It needs an OPA exception entry and is flagged in the PR for review. |

**Settled on 2026-11-30:** Neo4j and LangSmith are self-hosted in your tenant, GitHub is the system of record (no ITSM integration), AVM is mandatory, and OPA holds the policies and principles.

**Open questions (target design).** POC decisions still open are tracked in [open-decisions.md](open-decisions.md).

- [ ] Confirm the real estate size (workloads, subscriptions, regions) and the platform LZ flavour (ALZ Bicep, AVM ALZ or custom).
- [ ] Who are the reviewers and CODEOWNERS for test and prd, and do you have change windows?
- [ ] Licences: self-hosted LangSmith needs a LangChain Enterprise licence, and Neo4j clustering, RBAC and hot backups need Neo4j Enterprise. Are both OK to budget for?
- [ ] Who owns the OPA `policies` repo: the platform team, security, or both?
