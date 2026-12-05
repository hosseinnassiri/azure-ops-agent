#!/usr/bin/env bash
# Runs once, on the first start of an empty Postgres volume.
set -euo pipefail
psql -v ON_ERROR_STOP=1 --username postgres <<SQL
CREATE DATABASE langfuse;
CREATE ROLE opsagent LOGIN PASSWORD '${OPSAGENT_DB_PASSWORD}';
CREATE DATABASE opsagent OWNER opsagent;
\connect opsagent
CREATE EXTENSION IF NOT EXISTS vector;
SQL
