# Local stack

During the POC the agent runs on your machine with uv. Its stateful services run here in
Docker Compose; Azure holds only what the agent manages and calls.

| Service | URL (localhost only) | Used for |
| --- | --- | --- |
| Postgres 17 + pgvector | `localhost:5432`, databases `opsagent` and `langfuse` | Checkpoints, store, ops schema; Langfuse |
| Neo4j 5 Community + APOC | http://localhost:7474, `bolt://localhost:7687` | Estate graph, episodes and lessons |
| OPA 1.23 | http://localhost:8181 | Tool authorisation and change rules, serving `../policies` (reloads on change); decision logs on stdout |
| Langfuse (web, worker, ClickHouse, Redis, MinIO) | http://localhost:3000 | Traces, datasets and evals |

```bash
scripts/local-env.sh                                   # writes local/.env (secrets + Azure values)
docker compose -f local/docker-compose.yml --env-file local/.env up -d
docker compose -f local/docker-compose.yml --env-file local/.env ps
uv run opsagent --help                                 # the agent reads local/.env too
```

## Talk to the agent

```bash
uv run opsagent ask "Which resources does the pilot dev container app depend on?"
uv run opsagent chat                       # until you type exit
uv run opsagent chat --thread <id>         # continue a conversation (kept in Postgres)
```

The agent signs in to Foundry, Resource Graph and Log Analytics as sp-opsagent-local
(certificate from `local/.env`), or as your `az login` before the bootstrap. Every tool call
goes through OPA first: denials come back to the model as errors, and a call that needs an
approval (prd) pauses and asks you at the prompt. Each answer ends with its Langfuse trace.
It prints a `note:` for anything not configured yet (for example no Foundry endpoint before
`deploy-agent-lz`).

## Change something (M3)

```bash
docker build -t opsagent-sandbox:local local/sandbox    # once, and after local/sandbox changes
uv run opsagent change "Raise pilot's max replicas to 3 in dev and test"
```

A change run:

1. makes a worktree of `origin/main` on branch `agent/<runId>` under `.opsagent/worktrees/`
   and copies `origin/main`'s `policies/` beside it;
2. starts container `opsagent-sbx-<runId>` from `opsagent-sandbox:local` with the worktree at
   `/workspace`, the policies read-only, and the agent's certificate read-only (the container
   signs in to Azure as sp-opsagent-local: Reader, Contributor on rg-sandbox);
3. runs the agent with the sandbox as its filesystem: bicep_author edits, the verifier runs
   `bicep_validate`, `whatif` (rg-sandbox, with the target's values) and `sandbox_deploy`
   (stack `stk-sbx-<runId>`, expires after 1 hour, smoke test);
4. opens a pull request (label `agent-change`) with your `git` and `gh` sign-in and turns on
   auto-merge. CI and the dev/test what-if run on the PR; after merge the pipeline deploys
   dev, then test, and posts each post-deploy check on the PR. The prd stage waits for approval.

`--keep` keeps the worktree for a look afterwards. The sandbox stack stays until the
cleanup job deletes it (every 30 minutes, once expired). Sandbox runs leave the PostgreSQL
server out unless the change needs it (it adds ~10 minutes and cost).

Limits for now: the sandbox container has open egress and can read its own certificate (OPA
refuses `execute` commands that name it, but that is a filter, not a boundary); its rights
are the agent's own (Reader, Contributor on rg-sandbox).

`local/.env` and `local/secrets/` (the agent's certificate) are git-ignored. Re-run
`scripts/local-env.sh` after the bootstrap and after the first `deploy-agent-lz` to pick up
the Azure values; existing secrets are kept.

Data lives in Docker volumes (`docker volume ls | grep opsagent`). The estate graph can always
be rebuilt from Azure and Git with a full sync; `docker compose down -v` wipes everything.
