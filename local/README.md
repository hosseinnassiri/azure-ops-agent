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

`local/.env` and `local/secrets/` (the agent's certificate) are git-ignored. Re-run
`scripts/local-env.sh` after the bootstrap and after the first `deploy-agent-lz` to pick up
the Azure values; existing secrets are kept.

Data lives in Docker volumes (`docker volume ls | grep opsagent`). The estate graph can always
be rebuilt from Azure and Git with a full sync; `docker compose down -v` wipes everything.
