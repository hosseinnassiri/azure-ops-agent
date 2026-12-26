# GitHub webhook receiver (M10 slice 3b): the opsagent API on a small Python image, no
# sandbox tools. It checks the webhook signature and queues /commands, so it has to answer
# inside GitHub's 10 seconds even from a cold start.
#
# Build from the repo root:  docker build -f images/hooks/Dockerfile -t opsagent-hooks:local .
# CI builds it and pushes ghcr.io/hosseinnassiri/opsagent-hooks on main (hooks-image.yml).
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.9

FROM ${UV_IMAGE} AS uv

FROM python:3.12-slim

LABEL org.opencontainers.image.source="https://github.com/hosseinnassiri/azure-ops-agent" \
      org.opencontainers.image.description="Ops Agent GitHub webhook receiver (M10)" \
      org.opencontainers.image.licenses="MIT"

COPY --from=uv /uv /usr/local/bin/uv

ENV UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/opsagent/venv \
    PATH=/opt/opsagent/venv/bin:$PATH

WORKDIR /src
COPY pyproject.toml uv.lock .python-version README.md ./
COPY packages ./packages
RUN uv sync --locked --no-dev --no-editable --package opsagent-api \
 && rm -rf /root/.cache/uv

RUN useradd --system --uid 10001 hooks
USER hooks
EXPOSE 8000
CMD ["opsagent-api"]
