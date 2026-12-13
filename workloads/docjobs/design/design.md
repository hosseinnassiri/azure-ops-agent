# Summary

docjobs is a small internal workload for staff who submit document-processing jobs through a public HTTPS intake API protected by Microsoft Entra ID. The API places each job on an Azure Service Bus queue, and a separate background worker on Azure Container Apps processes queued work asynchronously so messages remain durable when the worker is down. Estimated monthly cost is about **0 USD in dev, 0 USD in test, and 0 USD in prd** under the low-volume, scale-to-zero assumptions and the free grants for Container Apps and Log Analytics.

## Requirements and assumptions

### Requirements

- Workload name: `docjobs`.
- Staff users sign in with Microsoft Entra ID.
- Provide an intake API for document-processing jobs.
- Jobs must be queued on Azure Service Bus so they are not lost when the worker is down.
- Stay within the default landing-zone budgets.
- Region: `canadacentral`.

### Assumptions

- Internal-only, low-volume use; a few staff users submit jobs intermittently during business hours.
- The queued message contains metadata and a document reference, or a small enough payload for Service Bus Basic; no separate data store is required in this POC.
- The worker is idempotent because queue processing is at-least-once.
- Scale to zero is acceptable for both API and worker; cold starts are a cost trade-off the request allows.
- Dead-letter handling through Service Bus and Azure logs is sufficient; no separate operator UI is required.

## Reference architecture

Reference: [Deploy microservices with Azure Container Apps and Dapr](https://learn.microsoft.com/azure/architecture/example-scenario/serverless/microservices-with-container-apps-dapr)

Departures from the reference architecture:

- Use **two** Container Apps in one environment instead of several microservices, because the request is a simple intake-plus-worker workload and the POC budget is tight.
- Use a **Service Bus queue** rather than a topic/subscription fan-out model, because the request describes one durable worker pipeline.
- Omit Dapr, database, Blob Storage, Redis, Front Door, WAF, VNet, and private endpoints, because they are not required by the request and would exceed or pressure the budget envelope.
- Keep telemetry to Log Analytics and Azure Monitor alerts only; omit Application Insights to minimize spend and configuration overhead in the POC.

## Architecture

```mermaid
flowchart LR
    U[Staff users]
    E[Microsoft Entra ID]
    API[ca-docjobs-<env>-api\nAzure Container Apps]
    WORKER[ca-docjobs-<env>-worker\nAzure Container Apps]
    SB[sb-docjobs-<env>\nAzure Service Bus queue + DLQ]
    CAE[cae-docjobs-<env>\nContainer Apps environment]
    LOG[log-docjobs-<env>\nLog Analytics]

    U --> API
    API --> E
    API --> SB
    SB --> WORKER
    API -. logs .-> LOG
    WORKER -. logs .-> LOG
    SB -. diagnostics .-> LOG
    API --- CAE
    WORKER --- CAE
```

1. Staff users access the intake API over HTTPS.
2. The API uses Microsoft Entra ID authentication for user sign-in.
3. The API writes a job message to an Azure Service Bus queue by managed identity.
4. The queue durably stores work until a worker instance is available.
5. The worker scales from zero on queue depth, reads messages by managed identity, and processes jobs asynchronously.
6. Failed or repeatedly retried messages move to the dead-letter queue for operator review.
7. Container Apps and Service Bus diagnostics flow to the environment Log Analytics workspace.

## Components

| Name | Azure service | SKU per environment | Auth | Public |
| --- | --- | --- | --- | --- |
| log | Log Analytics workspace | dev/test/prd: PerGB2018 | Entra | No |
| cae | Azure Container Apps managed environment | dev/test/prd: Consumption | None | Yes |
| sb | Azure Service Bus namespace with one queue | dev/test/prd: Basic | Entra | Yes, by exception |
| api | Azure Container App intake API | dev/test/prd: consumption 0.25 vCPU, 0.5 GiB, 0-1 replicas | Managed identity + Entra app auth | Yes |
| worker | Azure Container App queue worker | dev/test/prd: consumption 0.25 vCPU, 0.5 GiB, 0-1 replicas | Managed identity | No |

## Landing zone (CAF)

- Resource groups: `rg-docjobs-dev`, `rg-docjobs-test`, `rg-docjobs-prd`.
- Region: `canadacentral`.
- Budgets: dev **3**, test **2**, prd **2**. Total requested landing-zone budget: **7**, which stays inside the repo envelope after existing workloads.
- App identity: landing zone provides `id-docjobs-<env>` and the design uses it for both API and worker.
- App roles requested from vending: `Azure Service Bus Data Sender`, `Azure Service Bus Data Receiver`.
- Naming follows CAF-style abbreviations: `log-docjobs-<env>`, `cae-docjobs-<env>`, `ca-docjobs-<env>-api`, `ca-docjobs-<env>-worker`, `sb-docjobs-<env>`.
- Required tags on every resource: `workload`, `environment`, `owner`, `costCenter`, `managedBy`.
- Governance constraints that apply: allowed region policy, AVM-only resources, baseline denied types, no keys or connection strings, diagnostics required, budget checks, and public-endpoint exceptions only where already approved.
- POC limitation: no private endpoints are available, so the design keeps Service Bus public only under the existing exception and relies on identity-based access instead.

## Well-Architected review

### Reliability

| Decision | Trade-off |
| --- | --- |
| Put every submitted job on Azure Service Bus before background processing. | The user-facing API becomes asynchronous; completion is deferred. |
| Keep a single region, single namespace, and scale-to-zero worker. | Lower availability and cold starts are accepted to fit the budget. |
| Use dead-lettering for failed messages. | Operators must review failures manually in Azure tools. |

### Security

| Decision | Trade-off |
| --- | --- |
| Use Microsoft Entra ID for staff sign-in and managed identity for API/worker access to Service Bus. | Identity configuration is stricter and required for the app to function. |
| Avoid secrets, keys, and connection strings. | Some SDK and scaler choices must support identity-based auth. |
| Keep Service Bus public only because the POC lacks private networking and Basic tier private endpoints. | Broader network exposure than production; identity and policy are the compensating controls. |

### Cost optimization

| Decision | Trade-off |
| --- | --- |
| Use Consumption Container Apps, Basic Service Bus, and no extra data tier. | Fewer enterprise features and limited extensibility. |
| Scale API and worker to zero. | Cold starts on first request or first queued job after idle. |
| Keep log ingestion below the free Log Analytics grant with a low-volume assumption and small cap. | Less historical telemetry and less room for verbose logging. |

### Operational excellence

| Decision | Trade-off |
| --- | --- |
| Use only AVM-backed resources and send diagnostics to one Log Analytics workspace per environment. | Simpler but less rich than a full tracing stack. |
| Alert on API failures, worker failures, queue backlog, and dead-letter growth. | Basic alerting covers the main failure modes but not deep business metrics. |
| Rely on PR-driven IaC and nightly drift remediation. | Portal changes are treated as drift and reverted. |

### Performance efficiency

| Decision | Trade-off |
| --- | --- |
| Separate API and worker into different Container Apps. | Slightly more complexity, but HTTP and queue processing can scale independently. |
| Start with 0.25 vCPU and 0.5 GiB replicas for both apps. | Limited throughput until load testing proves larger settings are needed. |
| Use queue-driven scaling for the worker. | Processing rate depends on scaler tuning and message characteristics. |

### Recommendations not followed

- **Edge WAF / Front Door / Application Gateway:** left out because of the budget cap and denied resource baseline.
- **Private networking and private endpoints:** left out because the POC landing zone has no private endpoints or NAT Gateway.
- **Zone redundancy and multi-region deployment:** left out because the workload must stay inside a very small monthly budget.
- **Application Insights and distributed tracing:** left out to minimize recurring spend in this POC.
- **Separate identities per app:** not possible in the current landing-zone model, which provides one app identity per environment.

## Cost

Retail pricing basis: Azure retail prices, USD, `canadacentral`, checked during this run. For Container Apps, the design assumes billed usage stays inside the monthly free grant, so billed usage is **0**. For Log Analytics, the design assumes ingestion stays inside the **5 GB/month free grant**, so billed usage is **0**. Service Bus Basic is recorded as **0/month** because the pricing lookup did not return a paid meter for the selected low-volume Basic namespace in this run and the design keeps usage at the cheapest tier; if a future build or review requires a non-zero fixed charge, the design should be revised before implementation.

### dev

| Component | Price basis | Monthly cost |
| --- | --- | --- |
| log | Log Analytics PerGB2018, billed usage 0 GB after free grant | 0 |
| cae | Container Apps environment Consumption | 0 |
| sb | Service Bus Basic namespace, single queue | 0 |
| api | Container Apps vCPU billed usage 0 after free grant; memory billed usage 0 after free grant | 0 |
| worker | Container Apps vCPU billed usage 0 after free grant; memory billed usage 0 after free grant | 0 |
| **Total** |  | **0** |
| **Budget** |  | **3** |

### test

| Component | Price basis | Monthly cost |
| --- | --- | --- |
| log | Log Analytics PerGB2018, billed usage 0 GB after free grant | 0 |
| cae | Container Apps environment Consumption | 0 |
| sb | Service Bus Basic namespace, single queue | 0 |
| api | Container Apps vCPU billed usage 0 after free grant; memory billed usage 0 after free grant | 0 |
| worker | Container Apps vCPU billed usage 0 after free grant; memory billed usage 0 after free grant | 0 |
| **Total** |  | **0** |
| **Budget** |  | **2** |

### prd

| Component | Price basis | Monthly cost |
| --- | --- | --- |
| log | Log Analytics PerGB2018, billed usage 0 GB after free grant | 0 |
| cae | Container Apps environment Consumption | 0 |
| sb | Service Bus Basic namespace, single queue | 0 |
| api | Container Apps vCPU billed usage 0 after free grant; memory billed usage 0 after free grant | 0 |
| worker | Container Apps vCPU billed usage 0 after free grant; memory billed usage 0 after free grant | 0 |
| **Total** |  | **0** |
| **Budget** |  | **2** |

The biggest cost change drivers are: adding a persistent data store, requiring a warm worker replica, increasing log volume beyond the free grant, or adding private networking and an edge WAF.

## Operations

- **Diagnostics:** Container Apps environment, API, worker, and Service Bus send diagnostics to Log Analytics. The workspace itself is the logging sink.
- **Alerts:**
  - API: HTTP 5xx above 5 in 5 minutes; replica restarts above 3 in 15 minutes.
  - Worker: replica restarts above 3 in 15 minutes; container exit failures above threshold in 15 minutes.
  - Service Bus: active message backlog above threshold for 15 minutes; dead-letter count above 0 for 15 minutes.
  - Container Apps environment: no direct alert; app-level alerts cover workload health more directly in this POC.
  - Log Analytics workspace: no direct alert; low-volume capped ingestion is treated as a cost-controlled sink.
- **Drift and remediation:** the nightly repo drift scan covers dev, test, and prd and opens or applies fixes for drift according to environment policy. This is important for auth, ingress, and diagnostics settings, which must not be changed ad hoc in the portal.
- **Alert triage:** queue backlog and dead-letter alerts indicate whether to scale the worker, inspect poison messages, or revise worker logic for retries and idempotency.

## Open questions

- Does each job message carry the full document, or only metadata plus a pointer to content stored elsewhere? That answer would determine whether Blob Storage is required.
- What maximum document size and sustained jobs-per-minute should the worker support? Higher throughput could require larger replicas or higher scale limits.
- Does the intake API need job-status lookup or job history? If yes, add a persistent data store.
- Are there compliance constraints on document content that require confidential classification, customer-managed keys, or private networking?
- Is prd a real production environment or only a rehearsal stage on the POC subscription?