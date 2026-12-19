# Summary

Internal reference-data API for one team, hosted on Azure Container Apps in `canadacentral` across dev, test, and prd. The API uses Microsoft Entra ID authentication, serves a monthly refreshed JSON reference file, and sends diagnostics to a small Log Analytics workspace with basic alerts. Estimated monthly cost is about **1.1 per environment**, all of it the API's two metric alerts (usage stays within the free grants; measured 2026-12-19 at about 1 a month per environment); the main trade-off is cold starts and no private networking in this POC.

# Requirements and assumptions

## Requirements
- Small HTTP API on Azure Container Apps.
- Internal team access only.
- Microsoft Entra ID authentication.
- Reads a JSON reference file refreshed monthly.
- No database.
- Logs and alerts required.
- Cheapest possible design.
- Environments: dev, test, prd.
- Region: `canadacentral`.

## Assumptions
- Fewer than 50 internal users.
- Read-only API, with no write path and no business transaction store.
- Average load stays under 1 request/second and peak under 5 requests/second.
- The JSON file is small enough to package with the container image or place in ephemeral container storage, so no storage account is needed.
- Monthly refresh happens through the deployment pipeline or image rebuild, not by an end-user upload path.
- A few seconds of cold-start latency are acceptable in all environments because lowest cost is the priority.
- Data is classified as internal, not confidential.
- The workload can tolerate single-region deployment with no zone redundancy in this POC.

# Reference architecture

- Reference: [Deploy microservices with Azure Container Apps and Dapr](https://learn.microsoft.com/azure/architecture/example-scenario/serverless/microservices-with-container-apps-dapr)

## Departures from the reference
- Use **one API container app** instead of multiple microservices because the request is for a single small reference-data API.
- Omit **Dapr, Service Bus, Redis, Blob Storage, database, and Application Insights** because the workload has no eventing or persistent data requirement and cost is the primary driver.
- Use **built-in Container Apps ingress** only; no Front Door or Application Gateway because the workload is small and the budget does not allow an edge tier.
- Keep **public HTTPS ingress with Entra ID auth** because the POC does not provide private endpoints or a private ingress pattern.
- Run **scale to zero in dev, test, and prd** to minimize cost, accepting cold starts.

# Architecture

```mermaid
flowchart LR
    U[Internal team users] --> E[Microsoft Entra ID]
    U --> A[ca-refdata-env / ca-refdata-api]
    E --> A
    A --> J[Monthly JSON reference file]
    A --> L[log-refdata-env Log Analytics]
    CAE[cae-refdata-env Container Apps environment] --> A
    CAE --> L
```

## Workflow
1. An internal team member requests the reference-data API over HTTPS.
2. Microsoft Entra ID authenticates the caller.
3. The Container App authorizes the authenticated user and serves reference data from the JSON file.
4. The Container App writes platform and console diagnostics to Log Analytics.
5. Azure Monitor alerts on API failures and replica restarts.
6. The JSON file is refreshed monthly through the application delivery process.

# Components

| Name | Azure service | SKU per environment | Auth | Public |
|---|---|---|---|---|
| log | Log Analytics workspace | dev/test/prd: `PerGB2018` with daily cap | Entra | No |
| env | Azure Container Apps managed environment | dev/test/prd: `Consumption` | Managed identity | No |
| api | Azure Container Apps | dev/test/prd: `0.25 vCPU, 0.5 GiB, 0-1 replicas` | Entra | Yes |

# Landing zone (CAF)

- **Resource groups:** `rg-refdata-dev`, `rg-refdata-test`, `rg-refdata-prd`.
- **Region:** `canadacentral`.
- **Budgets:** dev `$2`, test `$2`, prd `$2`; chosen to stay within the remaining subscription envelope and still leave headroom above the near-zero estimate.
- **Identity:** use the vended app identity `id-refdata-<env>`; no extra identity resources.
- **App roles:** none requested for vending because there is no Key Vault, storage account, or database.
- **Naming:** CAF-style abbreviations such as `log-refdata-<env>`, `cae-refdata-<env>`, `ca-refdata-<env>`.
- **Tags:** `workload`, `environment`, `owner`, `costCenter`, `managedBy`.
- **Governance:** subscription Azure Policy applies allowed region, denied types baseline, required tags, diagnostics, and budget controls.
- **POC limitation:** no private endpoints are available, so this design uses Entra ID over public HTTPS for the API and keeps non-data services minimal.

# Well-Architected review

## Reliability

| Decision | Trade-off |
|---|---|
| Single region in `canadacentral` only | Regional outage causes downtime |
| One replica maximum need not stay warm; min replicas = 0 | First request after idle period can cold start |
| Keep architecture simple with no external state | No durable audit/history beyond logs |

## Security

| Decision | Trade-off |
|---|---|
| Entra ID authentication only; no keys or connection strings | Team access must be managed in Entra ID |
| No database or storage account | Simpler attack surface, but refresh process is image/content based |
| Public HTTPS ingress because private networking is unavailable in the POC | Network isolation is weaker than a private endpoint design |

## Cost optimization

| Decision | Trade-off |
|---|---|
| Consumption plan with scale to zero in all environments | Cold starts accepted |
| No Application Insights, Key Vault, storage account, or database | Fewer capabilities, lower observability depth |
| Small replica size: `0.25 vCPU`, `0.5 GiB` | Limited headroom for bursts or large payloads |

## Operational excellence

| Decision | Trade-off |
|---|---|
| AVM modules only for all resources | Design stays within supported module set, but less room for custom patterns |
| Diagnostics for every component to Log Analytics | Centralized logs, but minimal telemetry to save cost |
| Alerts on the API only (no platform metric for the others) | Basic supportability, but not a full SRE alert catalogue |

## Performance efficiency

| Decision | Trade-off |
|---|---|
| HTTP autoscale on Container Apps consumption | Efficient for low/variable load, but less predictable latency after idle |
| Small API reads local JSON content | Fast reads for a small file, but not suitable for large or frequently changing datasets |
| No cache tier | Simpler and cheaper, but no extra burst absorption |

## Recommendations not followed
- **Private networking / private endpoints:** intentionally omitted because the POC landing zone does not provide them.
- **Zone redundancy / multi-region:** intentionally omitted to stay inside the small budget envelope.
- **Application Insights and richer tracing:** intentionally omitted because this is one small API and Log Analytics plus Azure Monitor alerts is the cheaper baseline.

# Cost

Retail pricing source: Azure Retail Prices API, `canadacentral`, USD, retrieved during this design run.

## Pricing assumptions
- **Container Apps API:** priced from consumption meters for vCPU active usage (`$0.000034` per vCPU-second), memory active usage (`$0.000004` per GiB-second), and requests (`$0.40` per 1M requests). Estimated billed usage is `0` in dev, test, and prd because this design assumes traffic remains within the free grants when scaled to zero between use periods.
- **Log Analytics:** use `PerGB2018` with daily cap. Estimated billed ingestion is `0 GB/month after free grant` in dev, test, and prd.
- **Container Apps environment:** no separate monthly charge assumed for a consumption environment in this POC design.

## Cost table

| Environment | Component | Monthly cost | Usage basis |
|---|---|---:|---|
| dev | Log Analytics | $0.00 | 0 GB billed after free grant |
| dev | Container Apps environment | $0.00 | Consumption environment, no separate meter used |
| dev | API container app | $1.10 | 0 billed vCPU-seconds, GiB-seconds and requests after free grants; 2 metric alerts at 0.55 |
| dev | **Total** | **$1.10** | vs `$2` budget |
| test | Log Analytics | $0.00 | 0 GB billed after free grant |
| test | Container Apps environment | $0.00 | Consumption environment, no separate meter used |
| test | API container app | $1.10 | 0 billed vCPU-seconds, GiB-seconds and requests after free grants; 2 metric alerts at 0.55 |
| test | **Total** | **$1.10** | vs `$2` budget |
| prd | Log Analytics | $0.00 | 0 GB billed after free grant |
| prd | Container Apps environment | $0.00 | Consumption environment, no separate meter used |
| prd | API container app | $1.10 | 0 billed vCPU-seconds, GiB-seconds and requests after free grants; 2 metric alerts at 0.55 |
| prd | **Total** | **$1.10** | vs `$2` budget |

## Main cost drivers
- The largest future cost driver is keeping a warm replica in prd; always-on replicas would add idle vCPU-second and GiB-second charges.
- Log volume is the second main cost driver; verbose application logging would exceed the free grant first.
- If the JSON file later moves to external storage or if private networking is added, those would materially raise cost.

# Operations

## Alerts
- **log:** none. Azure Monitor has no metric for daily cap usage; the daily cap itself bounds spend.
- **env:** none. Container Apps environments have no failure metric; the api alerts cover the app.
- **api:** HTTP 5xx above 5 in 5 minutes; replica restarts above 3 in 15 minutes.

## Diagnostics
- Send Container Apps environment and app diagnostics to the per-environment Log Analytics workspace.
- Keep a daily cap on each workspace to bound spend.
- Use platform logs first; add application log enrichment only if support needs justify the ingestion cost.

## Run and support model
- Infrastructure is defined in Bicep through AVM modules after design approval.
- Nightly drift scan covers configuration drift in dev, test, and prd.
- Alert triage uses Azure Monitor signals and Log Analytics queries for first response.
- Monthly JSON refresh should be tracked as an application release so the updated file is auditable through deployment history.

## API and data refresh

The API is `workloads/refdata/app` (FastAPI, port 8080), image `ghcr.io/hosseinnassiri/refdata-api:<app/VERSION>`
built by deploy-workloads before dev. The reference data is `app/src/refdata_api/data/reference.json`,
bundled in the image. Monthly refresh: edit the file, set its `version` (for example `2027-01`), bump
`app/VERSION`, merge. Endpoints: `/healthz`, `/version`, `/v1/datasets`, `/v1/datasets/{name}`,
`/v1/datasets/{name}/{key}`.

## Entra ID sign-in

Built-in Container Apps authentication (Easy Auth) is on in every environment: anonymous
requests get 401. The API validates bearer tokens for its app registration, so there is no
client secret to store or rotate.

1. Create the registration once: `scripts/register-api-app.sh refdata` (prints the client ID).
2. Set `authClientId` to that ID in `dev`, `test` and `prd.bicepparam` and deploy. Until then
   sign-in stays on and nothing gets in.
3. Call the API with a token:
   `curl -H "Authorization: Bearer $(az account get-access-token --resource api://<client id> --query accessToken -o tsv)" https://<host>/`

## Custom domain (optional)

The API can be served on a custom domain, such as a free DuckDNS name (`refdata.duckdns.org`),
with a free Container Apps managed certificate. DuckDNS has A, AAAA and one TXT record per
name and no CNAME, so the domain uses the A-record route: the A record points at the
Container Apps environment's IP and the certificate is validated over HTTP. DuckDNS serves a
name's TXT record for every name under it, so `asuid.<domain>` answers with it.

1. Read the environment's IP and verification ID (deploy outputs `environmentIp` and
   `domainVerificationId`, or `az containerapp env show -g rg-refdata-<env> -n cae-refdata-<env>
   --query "{ip:properties.staticIp, txt:properties.customDomainConfiguration.customDomainVerificationId}"`).
2. In DuckDNS, set the name's IPv4 to that IP and its TXT record to the verification ID:
   `https://www.duckdns.org/update?domains=<name>&token=<token>&ip=<ip>&txt=<id>`.
   The IP doesn't change while the environment exists, so nothing has to keep it updated.
3. Set `customDomainName` in `<env>.bicepparam` and deploy. This adds the hostname and issues
   the certificate (a few minutes).
4. Set `customDomainBound = true` and deploy again. The API then answers on
   `https://<domain>/` (output `customDomainUrl`); the generated `*.azurecontainerapps.io` name
   keeps working and stays what the smoke test calls.

The app has to stay reachable from the internet for renewals (scale to zero is fine). One
DuckDNS name points at one environment, so each environment needs its own name.

# Open questions

1. Should the monthly JSON refresh come from a rebuilt image, or will the team later require a separate content source?
2. Does prd need network-level restriction beyond Entra ID, which would require future platform support for private ingress or approved IP controls?
3. What `owner` and `costCenter` values should be set when the landing zone is vended?
4. Are cold starts acceptable in prd, or should prd keep one warm replica at higher monthly cost?
