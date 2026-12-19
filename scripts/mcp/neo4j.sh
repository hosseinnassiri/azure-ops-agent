#!/usr/bin/env bash
# Read-only Neo4j MCP server (mcp-neo4j-cypher) for coding agents (.mcp.json), on stdio,
# against the local estate graph (docker compose: neo4j). Credentials come from local/.env,
# which scripts/local-env.sh writes; they are passed to the server, never printed.
# Nothing may be written to stdout here: it carries the MCP protocol.
set -euo pipefail
cd "$(dirname "$0")/../.."

if [[ ! -f local/.env ]]; then
  echo "neo4j MCP: local/.env not found; run scripts/local-env.sh first" >&2
  exit 1
fi
value() { sed -n "s/^$1=//p" local/.env | tail -1 | tr -d '\r"'; }

NEO4J_URI=$(value OPSAGENT_NEO4J_URI)
NEO4J_USERNAME=$(value OPSAGENT_NEO4J_USER)
NEO4J_PASSWORD=$(value OPSAGENT_NEO4J_PASSWORD)
export NEO4J_URI="${NEO4J_URI:-bolt://127.0.0.1:7687}" NEO4J_USERNAME="${NEO4J_USERNAME:-neo4j}"
export NEO4J_PASSWORD NEO4J_DATABASE=neo4j NEO4J_READ_ONLY=true NEO4J_RESPONSE_TOKEN_LIMIT=8000
exec uvx --quiet mcp-neo4j-cypher@0.6.0 --transport stdio --read-only
