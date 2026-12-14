# Agent image (M8): the opsagent CLI on top of the code sandbox image, so one container holds
# the agent and its sandbox tools (az, bicep, opa, PSRule, the Bicep and Azure MCP servers).
# Container Apps jobs run it with OPSAGENT_SANDBOX_BACKEND=local: change runs execute in this
# container (opsagent_tools.sandbox.LocalSandbox) instead of a Docker container per run.
#
# Build from the repo root, after the sandbox image:
#   docker build -t opsagent-sandbox:local local/sandbox
#   docker build -f images/agent/Dockerfile -t opsagent:local .
# CI builds both on main and pushes ghcr.io/hosseinnassiri/opsagent (agent-image.yml).
ARG SANDBOX_IMAGE=opsagent-sandbox:local
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.9

FROM ${UV_IMAGE} AS uv

FROM ${SANDBOX_IMAGE}

# The source label links the GHCR package to this repository on its first push, which lets
# the workflow's GITHUB_TOKEN create it and makes it public like the repo (as pilot-api).
LABEL org.opencontainers.image.source="https://github.com/hosseinnassiri/azure-ops-agent" \
      org.opencontainers.image.description="Ops Agent CLI with its sandbox tools (M8)" \
      org.opencontainers.image.licenses="MIT"

# GitHub CLI: change and fix runs open pull requests and issues with it.
RUN curl -fsSLo /usr/share/keyrings/githubcli-archive-keyring.gpg \
      https://cli.github.com/packages/githubcli-archive-keyring.gpg \
 && echo "deb [arch=amd64 signed-by=/usr/share/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" \
      > /etc/apt/sources.list.d/github-cli.list \
 && apt-get update && apt-get install -y --no-install-recommends gh \
 && rm -rf /var/lib/apt/lists/*

COPY --from=uv /uv /usr/local/bin/uv

# Ubuntu 24.04's python3 is 3.12, which the workspace allows; uv uses it instead of a download.
ENV UV_PYTHON=python3.12 \
    UV_PYTHON_DOWNLOADS=never \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PROJECT_ENVIRONMENT=/opt/opsagent/venv \
    PATH=/opt/opsagent/agent-bin:/opt/opsagent/venv/bin:/opt/opsagent/bin:$PATH \
    OPSAGENT_SANDBOX_BACKEND=local

WORKDIR /src
COPY pyproject.toml uv.lock .python-version README.md ./
COPY packages ./packages
RUN uv sync --locked --no-dev --no-editable --package opsagent-cli \
 && opsagent --help >/dev/null \
 && rm -rf /root/.cache/uv

COPY images/agent/bin/ /opt/opsagent/agent-bin/
RUN chmod +x /opt/opsagent/agent-bin/*
WORKDIR /repo
ENTRYPOINT ["/opt/opsagent/agent-bin/agent-entrypoint.sh"]
CMD ["--help"]
