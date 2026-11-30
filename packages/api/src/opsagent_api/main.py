"""Agent API. M0 ships probes and version; threads, runs, resume and webhooks land in M2-M3."""

from importlib.metadata import PackageNotFoundError, version

import uvicorn
from fastapi import FastAPI

from opsagent_core import Settings, get_settings


def _version() -> str:
    try:
        return version("opsagent-api")
    except PackageNotFoundError:  # pragma: no cover - only when run from a raw checkout
        return "0.0.0"


def create_app(settings: Settings | None = None) -> FastAPI:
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

    return app


def run() -> None:  # pragma: no cover - process entry point
    uvicorn.run(create_app(), host="0.0.0.0", port=8000)  # noqa: S104 - container port
