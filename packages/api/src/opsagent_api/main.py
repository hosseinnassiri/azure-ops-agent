"""Agent API. M0 ships probes and version; threads, runs, resume and webhooks land in M2-M3."""

import json
from importlib.metadata import PackageNotFoundError, version
from typing import Any, cast

import uvicorn
from fastapi import FastAPI, HTTPException, Request

from opsagent_api.github_hooks import Send, command_message, queue_sender, verify_signature
from opsagent_core import Settings, get_settings


def _version() -> str:
    try:
        return version("opsagent-api")
    except PackageNotFoundError:  # pragma: no cover - only when run from a raw checkout
        return "0.0.0"


def create_app(settings: Settings | None = None, send: Send | None = None) -> FastAPI:
    """``send`` puts a message on the agent-triggers queue (a fake in tests)."""
    settings = settings or get_settings()
    app = FastAPI(title="Ops Agent API", version=_version())

    @app.get("/healthz")
    def healthz() -> dict[str, str]:  # pyright: ignore[reportUnusedFunction]
        return {"status": "ok"}

    @app.get("/readyz")
    def readyz() -> dict[str, object]:  # pyright: ignore[reportUnusedFunction]
        # Dependency checks (Postgres, Neo4j, OPA) are added as each dependency is wired.
        return {"status": "ready", "checks": {}}

    @app.get("/version")
    def get_version() -> dict[str, str | None]:  # pyright: ignore[reportUnusedFunction]
        return {
            "version": _version(),
            "region": settings.region,
            "pilot_workload": settings.pilot_workload,
        }

    @app.post("/webhooks/github", status_code=202)
    async def github_webhook(request: Request) -> dict[str, str]:  # pyright: ignore[reportUnusedFunction]
        secret = settings.github_webhook_secret
        if secret is None:
            raise HTTPException(status_code=503, detail="webhook secret is not configured")
        body = await request.body()
        if not verify_signature(
            secret.get_secret_value(), body, request.headers.get("x-hub-signature-256")
        ):
            raise HTTPException(status_code=401, detail="bad signature")
        try:
            payload = json.loads(body)
        except ValueError:
            return {"status": "ignored"}
        fields = cast(dict[str, Any], payload) if isinstance(payload, dict) else {}
        message = command_message(
            request.headers.get("x-github-event", ""),
            fields,
            request.headers.get("x-github-delivery", ""),
        )
        if message is None:
            return {"status": "ignored"}
        forward = send or _default_sender(settings)
        if forward is None:
            raise HTTPException(status_code=503, detail="the queue is not configured")
        forward(message)
        return {"status": "queued"}

    return app


def _default_sender(settings: Settings) -> Send | None:
    if not settings.servicebus_namespace:
        return None
    from azure.identity import DefaultAzureCredential  # noqa: PLC0415

    return queue_sender(
        settings.servicebus_namespace, settings.servicebus_queue, DefaultAzureCredential()
    )


def run() -> None:  # pragma: no cover - process entry point
    uvicorn.run(create_app(), host="0.0.0.0", port=8000)  # noqa: S104 - container port
