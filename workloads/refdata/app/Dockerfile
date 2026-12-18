# refdata API image: ghcr.io/<owner>/refdata-api:<VERSION>, built and pushed by deploy-workloads.
FROM python:3.13-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project

FROM python:3.13-slim
ARG APP_VERSION=0.0.0-dev
LABEL org.opencontainers.image.source="https://github.com/hosseinnassiri/azure-ops-agent" \
      org.opencontainers.image.description="refdata workload API" \
      org.opencontainers.image.licenses="MIT"
RUN useradd --uid 10001 --no-create-home app
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
COPY src ./src
ENV PATH=/app/.venv/bin:$PATH PYTHONPATH=/app/src PYTHONUNBUFFERED=1 APP_VERSION=$APP_VERSION
USER 10001
EXPOSE 8080
CMD ["uvicorn", "refdata_api.main:app", "--host", "0.0.0.0", "--port", "8080", "--no-access-log"]
