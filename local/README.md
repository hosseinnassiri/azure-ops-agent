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
uv run opsagent ask "Which resources does the refapi dev container app depend on?"
uv run opsagent chat                       # until you type exit
uv run opsagent chat --thread <id>         # continue a conversation (kept in Postgres)
```

The agent signs in to Foundry, Resource Graph and Log Analytics as sp-opsagent-local
(certificate from `local/.env`), or as your `az login` before the bootstrap. Every tool call
goes through OPA first: denials come back to the model as errors, and a call that needs an
approval (prod) pauses and asks you at the prompt. Each answer ends with its Langfuse trace.
It prints a `note:` for anything not configured yet (for example no Foundry endpoint before
`deploy-agent-lz`).

`local/.env` and `local/secrets/` (the agent's certificate) are git-ignored. Re-run
`scripts/local-env.sh` after the bootstrap and after the first `deploy-agent-lz` to pick up
the Azure values; existing secrets are kept.

Data lives in Docker volumes (`docker volume ls | grep opsagent`). The estate graph can always
be rebuilt from Azure and Git with a full sync; `docker compose down -v` wipes everything.
