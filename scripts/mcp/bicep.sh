#!/usr/bin/env bash
# Bicep MCP server for coding agents (.mcp.json), on stdio. Runs the copy baked into the
# sandbox image (local/sandbox, same pinned version the Ops Agent uses), so the host needs no
# .NET. The repo is mounted at /workspace, so file paths given to the server start there.
# Needs Docker and the image: docker build -t opsagent-sandbox:local local/sandbox
# Nothing may be written to stdout here: it carries the MCP protocol.
set -euo pipefail
cd "$(dirname "$0")/../.."

image=${OPSAGENT_SANDBOX_IMAGE:-opsagent-sandbox:local}
if ! docker image inspect "$image" >/dev/null 2>&1; then
  echo "bicep MCP: image $image not found; run: docker build -t $image local/sandbox" >&2
  exit 1
fi
repo=$(pwd -W 2>/dev/null || pwd)  # Windows path in Git Bash, so Docker Desktop can mount it
# MSYS_NO_PATHCONV stops Git Bash rewriting /workspace and the entrypoint path.
MSYS_NO_PATHCONV=1 exec docker run --rm -i \
  -v "$repo:/workspace:ro" -w /workspace \
  --entrypoint /opt/opsagent/bin/bicep-mcp "$image"
