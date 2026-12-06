---
name: add-container-app
description: Add another Container App (API, worker or job) to an existing workload environment that already has a Container Apps environment, such as refapi.
---

# Add a Container App

1. Read `workloads/<workload>/main.bicep`. Reuse the existing managed environment
   (`cae` module) and the app identity (`app.id`, `app.clientId`); do not create a second
   environment.
2. Add one `module` using the same `br/public:avm/res/app/container-app` version the
   template already pins. Copy the existing `api` module's shape: workload profile
   `Consumption`, user-assigned identity, readiness probe, `cpu: json('0.25')`,
   `memory: '0.5Gi'`, scale 0..N.
3. Name it from the `names` map: add an entry (for example `worker: isSandbox ?
   'ca-${workloadName}-${envKey}-worker' : 'ca-${workloadName}-worker'`). Names must stay
   unique inside rg-sandbox, so sandbox names carry `envKey`.
4. New knobs (image, replicas, ingress on or off) become parameters with safe defaults; set
   environment values in the `.bicepparam` files only when they differ from the default.
5. Ingress: internal (`ingressExternal: false`) unless the request says it must be public.
   A worker without ingress sets `disableIngress: true`.
6. Add an output only if a smoke test or another resource needs it.
7. Run `bicep_validate`. Cost: Consumption apps that scale to zero cost nothing when idle.
